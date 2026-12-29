import urllib.parse
import json
import re
from collections import defaultdict, Counter
from pathlib import Path

import pandas as pd
import numpy as np
import streamlit as st

from endplay.types import Deal, Contract, Player, Rank
from endplay.dealer import generate_deals
from endplay.evaluate import hcp, is_balanced, controls, losers
from endplay.dds import solve_all_boards

# =====================================================================
# НАСТРОЙКИ СТРАНИЦЫ
# =====================================================================
st.set_page_config(page_title="Bridge Lead Simulator (DDS)", page_icon="🃏", layout="wide")
st.markdown("<style>.stAppDeployButton {display: none;}</style>", unsafe_allow_html=True)

PRESETS_FILE = Path("user_presets.json")

SEAT_TO_PLAYER = {
    "N": Player.north,
    "E": Player.east,
    "S": Player.south,
    "W": Player.west,
}

PLAYER_TO_SEAT = {
    Player.north: "N",
    Player.east: "E",
    Player.south: "S",
    Player.west: "W",
}

SEAT_ATTR = {
    "N": "north",
    "E": "east",
    "S": "south",
    "W": "west",
}

SEAT_NAMES = {
    "N": "Север (N)",
    "E": "Восток (E)",
    "S": "Юг (S)",
    "W": "Запад (W)",
}
SUITS_META = [
    ("S", "spades", "♠ Пики"),
    ("H", "hearts", "♥ Червы"),
    ("D", "diamonds", "♦ Бубны"),
    ("C", "clubs", "♣ Трефы"),
]

RANK_CHAR_MAP = {
    "A": Rank.RA, "K": Rank.RK, "Q": Rank.RQ, "J": Rank.RJ, "T": Rank.RT,
    "9": Rank.R9, "8": Rank.R8, "7": Rank.R7, "6": Rank.R6, "5": Rank.R5,
    "4": Rank.R4, "3": Rank.R3, "2": Rank.R2,
}

ROLE_STYLES = {
    "lead": {
        "badge": "⚔️ АТАКУЮЩИЙ (Первый ход)",
        "tab_tag": " ⚔️ Атака",
        "border": "#2563EB",
        "bg": "rgba(37, 99, 235, 0.12)",
        "text": "#60A5FA",
        "row_bg": "background-color: rgba(37, 99, 235, 0.18);",
    },
    "declarer": {
        "badge": "👑 РАЗЫГРЫВАЮЩИЙ",
        "tab_tag": " 👑 Разыгр.",
        "border": "#EA580C",
        "bg": "rgba(234, 88, 12, 0.12)",
        "text": "#FB923C",
        "row_bg": "background-color: rgba(234, 88, 12, 0.18);",
    },
    "dummy": {
        "badge": "🃏 БОЛВАН (Стол)",
        "tab_tag": " 🃏 Стол",
        "border": "#16A34A",
        "bg": "rgba(22, 163, 74, 0.08)",
        "text": "#4ADE80",
        "row_bg": "",
    },
    "partner": {
        "badge": "🛡️ ПАРТНЁР ЗАЩИТЫ",
        "tab_tag": " 🛡️ Защита",
        "border": "#64748B",
        "bg": "rgba(100, 116, 139, 0.08)",
        "text": "#94A3B8",
        "row_bg": "",
    },
}

NEUTRAL_SUIT = {"len": (0, 13), "hcp": (0, 10), "cards": ""}
NEUTRAL_HAND = {
    "hcp": (0, 37), "ctrl": (0, 12), "ltc": (0, 12), "bal": "Любой",
    "S": NEUTRAL_SUIT, "H": NEUTRAL_SUIT, "D": NEUTRAL_SUIT, "C": NEUTRAL_SUIT,
}
# =====================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# =====================================================================
def parse_contract(contract_str: str) -> Contract:
    cleaned = re.sub(r"\s+", "", contract_str.strip().upper())
    cleaned = re.sub(r"^([1-7])NT", r"\1N", cleaned)
    return Contract(cleaned)


def get_seat_roles(contract_str: str) -> dict[str, str]:
    """Определяет роль каждого места (lead, declarer, dummy, partner) по строке контракта."""
    try:
        c = parse_contract(contract_str)
        decl_seat = PLAYER_TO_SEAT[c.declarer]
        lead_seat = PLAYER_TO_SEAT[c.declarer.lho]
        dummy_seat = PLAYER_TO_SEAT[c.declarer.partner]
        partner_seat = PLAYER_TO_SEAT[c.declarer.rho]
        return {
            lead_seat: "lead",
            decl_seat: "declarer",
            dummy_seat: "dummy",
            partner_seat: "partner",
        }
    except Exception:
        return {"N": "partner", "E": "partner", "S": "partner", "W": "partner"}


def make_predeal(seat: str, hand_str: str) -> Deal:
    seats_map = {"N": "...", "E": "...", "S": "...", "W": "..."}
    seat = seat.upper()
    if seat not in seats_map:
        raise ValueError(f"Неверное место: {seat}. Ожидается N, E, S или W.")
    cleaned_hand = hand_str.strip().upper()
    if cleaned_hand:
        seats_map[seat] = cleaned_hand
    return Deal(f"N:{seats_map['N']} {seats_map['E']} {seats_map['S']} {seats_map['W']}")


def parse_required_ranks(cards_str: str) -> list[Rank]:
    s = cards_str.strip().upper().replace("10", "T")
    ranks = []
    for ch in s:
        if ch in (" ", ",", ";"):
            continue
        if ch not in RANK_CHAR_MAP:
            raise ValueError(f"Неизвестный номинал карты: '{ch}'. Допустимы: A, K, Q, J, T (или 10), 9-2.")
        ranks.append(RANK_CHAR_MAP[ch])
    return ranks


def make_trick_tracker():
    return [0] * 14


def build_pbn_string(
    deals: list[Deal],
    dds_per_deal: list[list[tuple[str, int]]],
    contract: Contract
) -> str:
    pbn_denom = "NT" if contract.denom.abbr == "N" else contract.denom.abbr
    pbn_contract = f"{contract.level}{pbn_denom}"
    declarer_char = contract.declarer.name[0].upper()

    lines = []
    for idx, (deal, results) in enumerate(zip(deals, dds_per_deal), start=1):
        leads_summary = ", ".join(f"{card}={tricks}" for card, tricks in results)
        pbn_deal = deal.to_pbn()
        if not pbn_deal.startswith("[Deal"):
            pbn_deal = f'[Deal "{pbn_deal}"]'

        lines.append('[Event "DDS Lead Simulation"]')
        lines.append(f'[Board "{idx}"]')
        lines.append('[Dealer "N"]')
        lines.append('[Vulnerable "None"]')
        lines.append(pbn_deal)
        lines.append(f'[Declarer "{declarer_char}"]')
        lines.append(f'[Contract "{pbn_contract}"]')
        lines.append(f'{{DDS defense tricks: {leads_summary}}}\n')

    return "\n".join(lines)

def build_hands_summary_df(
    deals: list[Deal],
    fixed_seat: str | None,
    roles_map: dict[str, str]
) -> pd.DataFrame:
    n_deals = len(deals)
    other_seats = [s for s in ("N", "E", "S", "W") if s != fixed_seat]
    stats = {
        s: {"hcp": 0, "S": 0, "H": 0, "D": 0, "C": 0, "shapes": Counter()}
        for s in other_seats
    }

    for deal in deals:
        for s in other_seats:
            hand = getattr(deal, SEAT_ATTR[s])
            ls, lh, ld, lc = len(hand.spades), len(hand.hearts), len(hand.diamonds), len(hand.clubs)
            stats[s]["hcp"] += hcp(hand)
            stats[s]["S"] += ls
            stats[s]["H"] += lh
            stats[s]["D"] += ld
            stats[s]["C"] += lc
            stats[s]["shapes"][f"{ls}-{lh}-{ld}-{lc}"] += 1

    role_labels = {
        "lead": "⚔️ Атака",
        "declarer": "👑 Разыгрывающий",
        "dummy": "🃏 Болван",
        "partner": "🛡️ Защита",
    }

    rows = []
    for s in other_seats:
        st_data = stats[s]
        role_key = roles_map.get(s, "partner")
        top_shapes = ", ".join(
            f"{shape} ({cnt / n_deals * 100:.1f}%)"
            for shape, cnt in st_data["shapes"].most_common(3)
        )
        rows.append({
            "Игрок": SEAT_NAMES[s],
            "Роль": role_labels[role_key],
            "_role_key": role_key,
            "Ср. HCP": round(st_data["hcp"] / n_deals, 2),
            "Ср. ♠": round(st_data["S"] / n_deals, 2),
            "Ср. ♥": round(st_data["H"] / n_deals, 2),
            "Ср. ♦": round(st_data["D"] / n_deals, 2),
            "Ср. ♣": round(st_data["C"] / n_deals, 2),
            "Топ-3 расклада (♠-♥-♦-♣)": top_shapes,
        })
    return pd.DataFrame(rows)


def render_role_banner(seat: str, role_key: str, extra_note: str = ""):
    style = ROLE_STYLES[role_key]
    st.markdown(
        f"""
        <div style="
            border-left: 6px solid {style['border']};
            background-color: {style['bg']};
            padding: 10px 14px;
            border-radius: 6px;
            margin-bottom: 12px;
        ">
            <span style="font-weight: 700; font-size: 1.05rem; color: {style['text']};">
                {SEAT_NAMES[seat]} — {style['badge']}
            </span>
            {f'<div style="margin-top: 4px; font-size: 0.9rem;">{extra_note}</div>' if extra_note else ''}
        </div>
        """,
        unsafe_allow_html=True,
    )

# =====================================================================
# СБРОС И УПРАВЛЕНИЕ ПОЛЬЗОВАТЕЛЬСКИМИ ПРЕСЕТАМИ
# =====================================================================
def reset_all_filters():
    """Сбрасывает состояние всех виджетов фильтров в session_state."""
    for s in ("N", "E", "S", "W"):
        st.session_state[f"{s}_hcp"] = (0, 37)
        st.session_state[f"{s}_ctrl"] = (0, 12)
        st.session_state[f"{s}_ltc"] = (0, 12)
        st.session_state[f"{s}_bal"] = "Любой"
        for suit_code in ("S", "H", "D", "C"):
            st.session_state[f"{s}_{suit_code}_len"] = (0, 13)
            st.session_state[f"{s}_{suit_code}_hcp"] = (0, 10)
            st.session_state[f"{s}_{suit_code}_cards"] = ""
    st.session_state["custom_python_expr"] = ""


def load_user_presets() -> dict:
    """Загружает сохранённые пользователем пресеты из JSON-файла."""
    if PRESETS_FILE.exists():
        try:
            return json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_user_presets_to_disk(presets: dict):
    """Сохраняет словарь пресетов на диск."""
    PRESETS_FILE.write_text(
        json.dumps(presets, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


if "user_presets" not in st.session_state:
    st.session_state["user_presets"] = load_user_presets()


def capture_current_as_preset(name: str, contract_str: str, fixed_seat: str | None) -> dict:
    """Собирает текущие настройки слайдеров и Python-выражения с привязкой к ролям."""
    r_map = get_seat_roles(contract_str)
    roles_data = {}

    for seat in ("N", "E", "S", "W"):
        if seat == fixed_seat:
            continue

        role_key = r_map[seat]
        suits_cfg = {}
        for s_code in ("S", "H", "D", "C"):
            suits_cfg[s_code] = {
                "len": list(st.session_state.get(f"{seat}_{s_code}_len", (0, 13))),
                "hcp": list(st.session_state.get(f"{seat}_{s_code}_hcp", (0, 10))),
                "cards": st.session_state.get(f"{seat}_{s_code}_cards", ""),
            }

        roles_data[role_key] = {
            "hcp": list(st.session_state.get(f"{seat}_hcp", (0, 37))),
            "ctrl": list(st.session_state.get(f"{seat}_ctrl", (0, 12))),
            "ltc": list(st.session_state.get(f"{seat}_ltc", (0, 12))),
            "bal": st.session_state.get(f"{seat}_bal", "Любой"),
            "suits": suits_cfg,
        }

    raw_expr = st.session_state.get("custom_python_expr", "").strip()
    templated_expr = raw_expr
    if raw_expr:
        for seat, role_key in r_map.items():
            seat_attr = SEAT_ATTR[seat]  # north, south, east, west
            templated_expr = re.sub(
                rf"\b{seat_attr}\b",
                f"{{{role_key}}}",
                templated_expr
            )


    return {
        "name": name,
        "contract_hint": contract_str,
        "roles": roles_data,
        "expr": templated_expr,
    }


def apply_selected_user_preset():
    """Применяет выбранный пользователем пресет к текущим слайдерам."""
    preset_name = st.session_state.get("selected_user_preset")
    if not preset_name or preset_name == "— Выберите сохранённый пресет —":
        return

    preset = st.session_state["user_presets"].get(preset_name)
    if not preset:
        return

    reset_all_filters()

    current_contract = st.session_state.get("contract_input", "3NT S")
    r_map = get_seat_roles(current_contract)
    role_to_seat = {role: seat for seat, role in r_map.items()}

    for role_key, rules in preset.get("roles", {}).items():
        seat = role_to_seat.get(role_key)
        if not seat:
            continue

        st.session_state[f"{seat}_hcp"] = tuple(rules.get("hcp", (0, 37)))
        st.session_state[f"{seat}_ctrl"] = tuple(rules.get("ctrl", (0, 12)))
        st.session_state[f"{seat}_ltc"] = tuple(rules.get("ltc", (0, 12)))
        st.session_state[f"{seat}_bal"] = rules.get("bal", "Любой")

        for suit_code in ("S", "H", "D", "C"):
            s_cfg = rules.get("suits", {}).get(suit_code, {})
            st.session_state[f"{seat}_{suit_code}_len"] = tuple(s_cfg.get("len", (0, 13)))
            st.session_state[f"{seat}_{suit_code}_hcp"] = tuple(s_cfg.get("hcp", (0, 10)))
            st.session_state[f"{seat}_{suit_code}_cards"] = s_cfg.get("cards", "")

    templated_expr = preset.get("expr", "")
    if templated_expr:
        attr_by_role = {role: SEAT_ATTR[seat] for seat, role in r_map.items()}
        try:
            st.session_state["custom_python_expr"] = templated_expr.format(**attr_by_role)
        except Exception:
            st.session_state["custom_python_expr"] = templated_expr


def delete_selected_user_preset():
    """Удаляет выбранный пресет из списка и с диска."""
    preset_name = st.session_state.get("selected_user_preset")
    if preset_name in st.session_state["user_presets"]:
        del st.session_state["user_presets"][preset_name]
        save_user_presets_to_disk(st.session_state["user_presets"])
        st.session_state["selected_user_preset"] = "— Выберите сохранённый пресет —"

# =====================================================================
# ИНТЕРФЕЙС: БЛОК 1. БАЗОВЫЕ ПАРАМЕТРЫ СДАЧИ
# =====================================================================
st.title("🃏 Симулятор первого хода и анализатор сдач (DDS)")

with st.container(border=True):
    st.subheader("1. Основные параметры сдачи")
    c1, c2, c3, c4, c5 = st.columns([1, 2, 1.3, 1.3, 1.4])
    with c1:
        my_seat = st.selectbox("Ваше место", ["W", "N", "E", "S"], index=0)
    with c2:
        my_hand = st.text_input(
            "Ваша рука (П.Ч.Б.Т) — оставьте пустым, если не фиксируете",
            value="95.T984.7542.AQ3"
        )
    with c3:
        contract_str = st.text_input("Контракт и разыгрывающий", value="3NT S", key="contract_input")
    with c4:
        target_deals = st.number_input(
            "Кол-во сдач (от 1)",
            min_value=1,
            max_value=20000,
            value=1000,
            step=100
        )
    with c5:
        st.write("")
        st.write("")
        generate_pbn = st.checkbox("Подготовить PBN-файл", value=False)

    roles_map = get_seat_roles(contract_str)
    lead_seats = [s for s, r in roles_map.items() if r == "lead"]
    decl_seats = [s for s, r in roles_map.items() if r == "declarer"]

    if lead_seats and decl_seats:
        l_seat, d_seat = lead_seats[0], decl_seats[0]
        l_st, d_st = ROLE_STYLES["lead"], ROLE_STYLES["declarer"]
        leg1, leg2 = st.columns(2)
        with leg1:
            st.markdown(
                f"<div style='border: 1px solid {l_st['border']}; background: {l_st['bg']}; "
                f"padding: 6px 12px; border-radius: 6px; color: {l_st['text']}; font-weight: 600;'>"
                f"⚔️ Атакующая рука (первый ход): {SEAT_NAMES[l_seat]}</div>",
                unsafe_allow_html=True,
            )
        with leg2:
            st.markdown(
                f"<div style='border: 1px solid {d_st['border']}; background: {d_st['bg']}; "
                f"padding: 6px 12px; border-radius: 6px; color: {d_st['text']}; font-weight: 600;'>"
                f"👑 Рука разыгрывающего: {SEAT_NAMES[d_seat]}</div>",
                unsafe_allow_html=True,
            )

# =====================================================================
# ИНТЕРФЕЙС: БЛОК 2. ПОЛЬЗОВАТЕЛЬСКИЕ ПРЕСЕТЫ И ФИЛЬТРЫ РУК
# =====================================================================
hdr_col, rst_col = st.columns([4, 1])
with hdr_col:
    st.subheader("2. Фильтры параметров для каждой руки")
with rst_col:
    st.button("🔄 Сбросить все фильтры", on_click=reset_all_filters, width="stretch")

with st.container(border=True):
    p_col1, p_col2, p_col3, p_col4, p_col5 = st.columns([2.2, 0.5, 2.0, 1.0, 0.6])

    preset_options = ["— Выберите сохранённый пресет —"] + list(st.session_state["user_presets"].keys())
    with p_col1:
        chosen_preset = st.selectbox(
            "Загрузить пресет",
            options=preset_options,
            key="selected_user_preset",
            on_change=apply_selected_user_preset,
            label_visibility="collapsed",
        )
    with p_col2:
        has_chosen = chosen_preset != "— Выберите сохранённый пресет —"
        st.button(
            "🗑️",
            help="Удалить выбранный пресет",
            disabled=not has_chosen,
            on_click=delete_selected_user_preset,
            width="stretch",
        )
    with p_col3:
        new_preset_name = st.text_input(
            "Название нового пресета",
            placeholder="Название нового пресета (напр. 1NT-3NT без Стеймана)...",
            label_visibility="collapsed",
            key="new_preset_name_input",
        )
    with p_col4:
        if st.button("💾 Сохранить", width="stretch"):
            clean_name = new_preset_name.strip()
            if not clean_name:
                st.toast("⚠️ Введите название пресета перед сохранением.")
            else:
                fixed = my_seat if my_hand.strip() else None
                preset_obj = capture_current_as_preset(clean_name, contract_str, fixed)
                st.session_state["user_presets"][clean_name] = preset_obj
                save_user_presets_to_disk(st.session_state["user_presets"])
                st.toast(f"✅ Пресет «{clean_name}» сохранён!")
                st.rerun()
    with p_col5:
        presets_json_str = json.dumps(
            st.session_state["user_presets"], ensure_ascii=False, indent=2
        )
        st.download_button(
            "⬇️",
            data=presets_json_str,
            file_name="user_presets.json",
            mime="application/json",
            help="Экспортировать все пресеты в JSON-файл",
            disabled=len(st.session_state["user_presets"]) == 0,
            width="stretch",
        )

    with st.expander("⬆️ Импорт пресетов из JSON-файла", expanded=False):
        if "import_uploader_key" not in st.session_state:
            st.session_state["import_uploader_key"] = 0

        uploaded_presets = st.file_uploader(
            "Выберите файл user_presets.json для добавления в вашу базу",
            type=["json"],
            key=f"presets_uploader_{st.session_state['import_uploader_key']}",
        )
        if uploaded_presets is not None:
            try:
                raw_data = json.loads(uploaded_presets.read().decode("utf-8"))
                if isinstance(raw_data, dict):
                    valid_items = {
                        k: v for k, v in raw_data.items()
                        if isinstance(v, dict) and "roles" in v
                    }
                    if valid_items:
                        st.session_state["user_presets"].update(valid_items)
                        save_user_presets_to_disk(st.session_state["user_presets"])
                        st.session_state["import_uploader_key"] += 1
                        st.toast(f"✅ Импортировано пресетов: {len(valid_items)}")
                        st.rerun()
                    else:
                        st.warning("В файле не найдено ни одного корректного пресета.")
                else:
                    st.error("Неверный формат файла: ожидается JSON-объект со словарём пресетов.")
            except Exception as e:
                st.error(f"Ошибка при чтении JSON-файла: {e}")


seat_order = ["N", "E", "S", "W"]
seat_arrows = {"N": "⬆️", "E": "➡️", "S": "⬇️", "W": "⬅️"}
tab_titles = [
    f"{seat_arrows[s]} {SEAT_NAMES[s]}{ROLE_STYLES[roles_map[s]]['tab_tag']}"
    for s in seat_order
]

seat_filters = {}
tabs = st.tabs(tab_titles)

for tab, seat in zip(tabs, seat_order):
    with tab:
        role_key = roles_map[seat]
        is_fixed_hand = (seat == my_seat) and bool(my_hand.strip())

        if is_fixed_hand:
            render_role_banner(
                seat,
                role_key,
                extra_note=f"Рука полностью зафиксирована вашими картами: **{my_hand.strip().upper()}**. Чтобы открыть фильтры, очистите поле «Ваша рука»."
            )
            seat_filters[seat] = None
            continue

        render_role_banner(seat, role_key)
        preset = NEUTRAL_HAND

        with st.container(border=True):
            st.markdown(f"**Общие параметры руки — {SEAT_NAMES[seat]}**")
            g1, g2, g3, g4 = st.columns([1.4, 1.2, 1.2, 1.6])
            with g1:
                f_hcp = st.slider(
                    "Всего HCP (очков)", 0, 37, preset["hcp"], key=f"{seat}_hcp"
                )
            with g2:
                f_ctrl = st.slider(
                    "Контроли (A=2, K=1)", 0, 12, preset["ctrl"], key=f"{seat}_ctrl"
                )
            with g3:
                f_ltc = st.slider(
                    "Проигрывающие (LTC)", 0, 12, preset["ltc"], key=f"{seat}_ltc"
                )
            with g4:
                f_bal = st.radio(
                    "Тип расклада",
                    ["Любой", "Только ровный", "Только неровный"],
                    index=0,
                    horizontal=True,
                    key=f"{seat}_bal"
                )

        suit_cols = st.columns(4)
        suit_rules = {}

        for col, (s_code, s_attr, s_label) in zip(suit_cols, SUITS_META):
            with col:
                with st.container(border=True):
                    st.markdown(f"#### {s_label}")
                    s_preset = preset[s_code]

                    s_len = st.slider(
                        "Количество карт",
                        0, 13, s_preset["len"],
                        key=f"{seat}_{s_code}_len"
                    )
                    s_hcp = st.slider(
                        "Очки (HCP) в масти",
                        0, 10, s_preset["hcp"],
                        key=f"{seat}_{s_code}_hcp"
                    )
                    s_cards = st.text_input(
                        "Обязательные карты (напр. AK)",
                        value=s_preset["cards"],
                        placeholder="Напр.: A, KQ, T9",
                        key=f"{seat}_{s_code}_cards"
                    )

                    suit_rules[s_attr] = {
                        "len": s_len,
                        "hcp": s_hcp,
                        "cards_raw": s_cards,
                    }

        seat_filters[seat] = {
            "hcp": f_hcp,
            "ctrl": f_ctrl,
            "ltc": f_ltc,
            "bal": f_bal,
            "suits": suit_rules,
        }

# =====================================================================
# ИНТЕРФЕЙС: БЛОК 3. ДОПОЛНИТЕЛЬНОЕ УСЛОВИЕ НА DEALER SYNTAX
# =====================================================================
if "show_dealer_help" not in st.session_state:
    st.session_state["show_dealer_help"] = False

def toggle_dealer_help():
    st.session_state["show_dealer_help"] = not st.session_state["show_dealer_help"]

with st.expander("3. Дополнительное условие на языке Dealer (для сложных/межмастных правил)", expanded=False):
    # Когда шпаргалка открыта, расширяем правую колонку для удобного чтения
    col_ratios = [2.2, 1.8] if st.session_state["show_dealer_help"] else [3.3, 1.2]
    expr_col, help_col = st.columns(col_ratios)

    with expr_col:
        custom_expr = st.text_area(
            "Доступны: north, south, east, west; масти: spades(), hearts(), diamonds(), clubs(); "
            "функции: hcp(), shape(), controls(), losers(); операторы: &&, ||, !",
            value="",
            placeholder="Например: shape(south, any 4333 + any 4432 + any 5332 - 5xxx - x5xx)",
            height=140 if st.session_state["show_dealer_help"] else 90,
            key="custom_python_expr"
        )

    with help_col:
        if not st.session_state["show_dealer_help"]:
            st.write("")
            st.write("")
            st.button(
                "📖 Шпаргалка по shape() и Dealer",
                on_click=toggle_dealer_help,
                width="stretch",
            )
        else:
            with st.container(border=True):
                h_title, h_close = st.columns([4, 1])
                with h_title:
                    st.markdown("**📖 Шпаргалка по `shape()` и Dealer**")
                with h_close:
                    st.button(
                        "✖️",
                        help="Закрыть шпаргалку",
                        on_click=toggle_dealer_help,
                        width="stretch",
                    )

                st.markdown(
                    """
                    **Функция `shape(рука, шаблон)`** — порядок мастей всегда фиксированный: **♠ — ♥ — ♦ — ♣** (`north`, `south`, `east`, `west`).

                    * **Точный расклад:** `shape(north, 5422)`
                    * **Любой порядок (`any`):** `shape(south, any 4432)`
                    * **Любая длина (`x`):** `shape(north, 5xxx)` (10–13 карт: `t`, `j`, `q`, `k`)
                    * **Объединение (`+`) и исключение (`-`):**
                      * `shape(south, any 4333 + any 4432 + any 5332)` — ровный
                      * `shape(south, any 4333 + any 4432 + any 5332 - 5xxx - x5xx)` — ровный без 5-ки мажора
                      * `shape(north, xx55 + xx6x + xxx6)` — 5-5 в минорах или 6+

                    ---
                    **Другие функции и операторы:**
                    * **Длины:** `spades(north)`, `hearts(north)`, `diamonds(north)`, `clubs(north)`
                    * **Сила:** `hcp(south)`, `hcp(south, spades)`, `controls(south)`, `losers(south)`
                    * **Логика:** `&&` (И), `||` (ИЛИ), `!` (НЕ), скобки `( ... )`

                    ```text
                    shape(north, xx54 + xx45 + xx55) && hcp(north) >= 10
                    ```
                    """
                )

run_btn = st.button("🚀 Запустить генерацию и DDS-анализ", type="primary", width="stretch")




# =====================================================================
# ВЕКТОРИЗОВАННЫЙ NUMPY-ГЕНЕРАТОР СДАЧ
# =====================================================================
CARD_HCP = np.tile([0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4], 4).astype(np.int8)
CARD_CTRL = np.tile([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2], 4).astype(np.int8)
CARD_SUIT = np.repeat([0, 1, 2, 3], 13).astype(np.int8)  # 0=S, 1=H, 2=D, 3=C
CARD_RANK = np.tile(np.arange(13, dtype=np.int8), 4)
RANK_STRS = ["2", "3", "4", "5", "6", "7", "8", "9", "T", "J", "Q", "K", "A"]
RANK_TO_IDX = {r: i for i, r in enumerate(RANK_STRS)}

def parse_hand_to_card_ids(hand_str: str) -> list[int]:
    """Переводит строку руки '95.T984.7542.AQ3' в список ID карт 0..51."""
    cleaned = hand_str.strip().upper().replace("10", "T")
    if not cleaned:
        return []
    parts = cleaned.split(".")
    if len(parts) != 4:
        raise ValueError("Рука должна состоять из 4 мастей через точку (П.Ч.Б.Т).")
    ids = []
    for s_idx, suit_chars in enumerate(parts):
        for ch in suit_chars:
            if ch not in RANK_TO_IDX:
                raise ValueError(f"Неизвестный номинал '{ch}' в руке.")
            cid = s_idx * 13 + RANK_TO_IDX[ch]
            if cid in ids:
                raise ValueError(f"Дубликат карты '{ch}' в руке.")
            ids.append(cid)
    if len(ids) != 13:
        raise ValueError(f"В зафиксированной руке должно быть 13 карт (сейчас {len(ids)}).")
    return ids

def card_ids_to_pbn_hand(cids: np.ndarray) -> str:
    """Конвертирует массив из 13 ID карт в строку PBN вида 'AK32.Q98.T4.J954'."""
    suits = [[], [], [], []]
    for cid in np.sort(cids)[::-1]:
        suits[cid // 13].append(RANK_STRS[cid % 13])
    return ".".join("".join(s) for s in suits)

def fast_numpy_generate_deals(
    fixed_seat: str | None,
    fixed_hand_str: str,
    filters: dict,
    target_count: int,
    extra_dealer_expr: str = "",
    progress_bar=None,
    max_attempts: int = 10_000_000,
    np_batch_size: int = 25000,
) -> list[Deal]:
    """Сверхбыстрая генерация сдач через векторизацию NumPy."""
    fixed_ids = parse_hand_to_card_ids(fixed_hand_str) if fixed_seat else []
    fixed_set = set(fixed_ids)
    rem_deck = np.array([c for c in range(52) if c not in fixed_set], dtype=np.int8)
    n_rem = len(rem_deck)

    open_seats = [s for s in ("N", "E", "S", "W") if s != fixed_seat]
    rng = np.random.default_rng()
    collected_deals: list[Deal] = []

    suit_map = {"spades": 0, "hearts": 1, "diamonds": 2, "clubs": 3}

    # Если есть выражение Dealer из Блока 3, компилируем его через endplay
    def check_dealer_shape(hand_obj, pattern_str: str) -> bool:
        """Проверяет руку на соответствие паттерну Dealer shape (напр. 'any 4432 + 5xxx - 54xx')."""
        actual = (
            len(hand_obj.spades),
            len(hand_obj.hearts),
            len(hand_obj.diamonds),
            len(hand_obj.clubs),
        )
        actual_sorted = tuple(sorted(actual))

        def match_single_token(tok: str) -> bool:
            tok = tok.strip().lower()
            is_any = False
            if tok.startswith("any "):
                is_any = True
                tok = tok[4:].strip()

            if len(tok) != 4:
                raise ValueError(f"Некорректный шаблон длины в shape(): '{tok}' (ожидается 4 символа, напр. 4432 или 5xxx)")

            # Преобразуем символы '0'-'9', 't'(10), 'j'(11), 'q'(12), 'k'(13), 'x'(любое)
            char_to_val = {
                "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6,
                "7": 7, "8": 8, "9": 9, "t": 10, "j": 11, "q": 12, "k": 13,
            }

            if not is_any:
                for ch, suit_len in zip(tok, actual):
                    if ch == "x":
                        continue
                    if ch not in char_to_val:
                        raise ValueError(f"Неизвестный символ '{ch}' в shape()")
                    if suit_len != char_to_val[ch]:
                        return False
                return True
            else:
                if "x" not in tok:
                    target_sorted = tuple(sorted(char_to_val[ch] for ch in tok))
                    return actual_sorted == target_sorted
                else:
                    from itertools import permutations
                    for perm in set(permutations(actual)):
                        ok = True
                        for ch, suit_len in zip(tok, perm):
                            if ch == "x":
                                continue
                            if suit_len != char_to_val[ch]:
                                ok = False
                                break
                        if ok:
                            return True
                    return False

        # Разбиваем выражение на части по '+' и '-'
        tokens = re.split(r"([+-])", pattern_str)
        matched = False
        current_op = "+"
        for part in tokens:
            part = part.strip()
            if not part:
                continue
            if part in ("+", "-"):
                current_op = part
                continue
            if current_op == "+":
                if match_single_token(part):
                    matched = True
            elif current_op == "-":
                if match_single_token(part):
                    matched = False
        return matched

    def compile_dealer_expr(expr_str: str):
        s = expr_str.strip()
        if not s:
            return None

        # 1. Транслируем shape(north, any 4432 + 5332) -> check_dealer_shape(d.north, "any 4432 + 5332")
        s = re.sub(
            r"\bshape\s*\(\s*(north|south|east|west)\s*,\s*([^)]+)\)",
            lambda m: f'check_dealer_shape(d.{m.group(1)}, "{m.group(2).strip()}")',
            s,
        )

        # 2. Логические операторы Dealer -> Python
        s = s.replace("&&", " and ").replace("||", " or ")
        s = re.sub(r"!(?!=)", " not ", s)

        # 3. Функции мастей: spades(north) -> len(d.north.spades)
        for suit_name in ("spades", "hearts", "diamonds", "clubs"):
            s = re.sub(
                rf"\b{suit_name}\s*\(\s*(north|south|east|west)\s*\)",
                rf"len(d.\1.{suit_name})",
                s,
            )

        # 4. hcp(north, spades) -> hcp(d.north.spades)
        s = re.sub(
            r"\bhcp\s*\(\s*(north|south|east|west)\s*,\s*(spades|hearts|diamonds|clubs)\s*\)",
            r"hcp(d.\1.\2)",
            s,
        )

        # 5. hcp(north), controls(north), losers(north) -> hcp(d.north)
        for fn_name in ("hcp", "controls", "losers"):
            s = re.sub(
                rf"\b{fn_name}\s*\(\s*(north|south|east|west)\s*\)",
                rf"{fn_name}(d.\1)",
                s,
            )

        code = compile(s, "<dealer_expr>", "eval")
        safe_globals = {
            "__builtins__": {},
            "hcp": hcp,
            "controls": controls,
            "losers": losers,
            "is_balanced": is_balanced,
            "check_dealer_shape": check_dealer_shape,
            "len": len,
        }
        return lambda deal_obj: bool(eval(code, safe_globals, {"d": deal_obj}))

    dealer_checker = compile_dealer_expr(extra_dealer_expr)


    # Предварительно парсим обязательные карты из фильтров
    parsed_req_cards: dict[str, list[int]] = {s: [] for s in open_seats}
    for seat in open_seats:
        flt = filters.get(seat)
        if flt:
            for s_attr, s_idx in suit_map.items():
                req_ranks = parse_required_ranks(flt["suits"][s_attr]["cards_raw"])
                for r in req_ranks:
                    cid = s_idx * 13 + RANK_TO_IDX[r.abbr]
                    if cid in fixed_set:
                        raise ValueError(f"Карта {r.abbr} в масти {s_attr} уже находится в вашей фиксированной руке!")
                    parsed_req_cards[seat].append(cid)

    clean_fixed_str = fixed_hand_str.strip().upper().replace("10", "T") if fixed_seat else ""
    attempts = 0

    while len(collected_deals) < target_count and attempts < max_attempts:
        cur_batch = min(np_batch_size, max_attempts - attempts)
        attempts += cur_batch

        # Равномерная случайная перестановка оставшихся карт для cur_batch сдач
        rand_keys = rng.random((cur_batch, n_rem))
        perms = rem_deck[np.argsort(rand_keys, axis=1)]

        valid_mask = np.ones(cur_batch, dtype=bool)
        seat_hands = {}

        for idx, seat in enumerate(open_seats):
            h_cards = perms[:, idx * 13 : (idx + 1) * 13]
            seat_hands[seat] = h_cards
            flt = filters.get(seat)
            if flt is None:
                continue

            # 1. Обязательные конкретные карты
            for req_cid in parsed_req_cards[seat]:
                valid_mask &= (h_cards == req_cid).any(axis=1)
            if not valid_mask.any():
                break

            # 2. Общие HCP
            lo, hi = flt["hcp"]
            if lo > 0 or hi < 37:
                h_hcp = CARD_HCP[h_cards].sum(axis=1)
                valid_mask &= (h_hcp >= lo) & (h_hcp <= hi)
                if not valid_mask.any():
                    break

            # 3. Контроли
            c_lo, c_hi = flt["ctrl"]
            if c_lo > 0 or c_hi < 12:
                h_ctrl = CARD_CTRL[h_cards].sum(axis=1)
                valid_mask &= (h_ctrl >= c_lo) & (h_ctrl <= c_hi)
                if not valid_mask.any():
                    break

            # 4. Длины мастей и HCP в мастях
            suits_arr = CARD_SUIT[h_cards]
            suit_lens = []
            for s_attr, s_idx in suit_map.items():
                in_suit = (suits_arr == s_idx)
                s_len = in_suit.sum(axis=1)
                suit_lens.append(s_len)

                s_rule = flt["suits"][s_attr]
                slo, shi = s_rule["len"]
                if slo > 0 or shi < 13:
                    valid_mask &= (s_len >= slo) & (s_len <= shi)

                sh_lo, sh_hi = s_rule["hcp"]
                if sh_lo > 0 or sh_hi < 10:
                    s_hcp = (CARD_HCP[h_cards] * in_suit).sum(axis=1)
                    valid_mask &= (s_hcp >= sh_lo) & (s_hcp <= sh_hi)

            if not valid_mask.any():
                break

            # 5. Равномерность расклада (4333, 4432, 5332)
            if flt["bal"] != "Любой":
                lens_mat = np.sort(np.stack(suit_lens, axis=1), axis=1)
                is_bal = (
                    ((lens_mat[:, 0] == 3) & (lens_mat[:, 1] == 3) & (lens_mat[:, 2] == 3) & (lens_mat[:, 3] == 4))
                    | ((lens_mat[:, 0] == 2) & (lens_mat[:, 1] == 3) & (lens_mat[:, 2] == 4) & (lens_mat[:, 3] == 4))
                    | ((lens_mat[:, 0] == 2) & (lens_mat[:, 1] == 3) & (lens_mat[:, 2] == 3) & (lens_mat[:, 3] == 5))
                )
                valid_mask &= is_bal if flt["bal"] == "Только ровный" else ~is_bal
                if not valid_mask.any():
                    break

            # 6. Проигрывающие (LTC)
            l_lo, l_hi = flt["ltc"]
            if l_lo > 0 or l_hi < 12:
                ltc_total = np.zeros(cur_batch, dtype=np.int8)
                ranks_arr = CARD_RANK[h_cards]
                for s_idx in range(4):
                    in_s = (suits_arr == s_idx)
                    s_len = in_s.sum(axis=1)
                    max_losers = np.minimum(s_len, 3)
                    has_a = (in_s & (ranks_arr == 12)).any(axis=1)
                    has_k = (in_s & (ranks_arr == 11)).any(axis=1) & (s_len >= 2)
                    has_q = (in_s & (ranks_arr == 10)).any(axis=1) & (s_len >= 3)
                    winners = has_a.astype(np.int8) + has_k.astype(np.int8) + has_q.astype(np.int8)
                    ltc_total += np.maximum(0, max_losers - winners)
                valid_mask &= (ltc_total >= l_lo) & (ltc_total <= l_hi)

        # Собираем только прошедшие фильтр сдачи в объекты endplay.types.Deal
        valid_indices = np.where(valid_mask)[0]
        for v_idx in valid_indices:
            pbn_hands = {}
            if fixed_seat:
                pbn_hands[fixed_seat] = clean_fixed_str
            for seat in open_seats:
                pbn_hands[seat] = card_ids_to_pbn_hand(seat_hands[seat][v_idx])

            d = Deal(f"N:{pbn_hands['N']} {pbn_hands['E']} {pbn_hands['S']} {pbn_hands['W']}")
            if dealer_checker is not None and not dealer_checker(d):
                continue

            collected_deals.append(d)
            if len(collected_deals) >= target_count:
                break

        if progress_bar is not None:
            pct = min(0.5, (len(collected_deals) / target_count) * 0.5)
            progress_bar.progress(
                pct,
                text=f"Сгенерировано {len(collected_deals)} / {target_count} сдач (проверено {attempts // 1000} тыс.)..."
            )

    return collected_deals

# =====================================================================
# ВЫПОЛНЕНИЕ СИМУЛЯЦИИ
# =====================================================================
if run_btn:
    try:
        contract = parse_contract(contract_str)
        fixed_seat = my_seat if my_hand.strip() else None
        lead_player = contract.declarer.lho
    except Exception as e:
        st.error(f"Ошибка в настройках контракта или руки: {e}")
        st.stop()

    if fixed_seat and SEAT_TO_PLAYER[fixed_seat] != lead_player:
        st.warning(
            f"⚠️ Внимание: контракт играет **{contract.declarer.name.upper()}**, "
            f"первый ход у **{lead_player.name.upper()}**, а ваша рука задана как **{fixed_seat}**!"
        )

    tricks_to_defeat = 14 - (6 + contract.level)
    st.info(
        f"**Контракт:** {contract} | **Первый ход (⚔️ Атака):** {lead_player.name.upper()} | "
        f"**Разыгрывающий (👑):** {contract.declarer.name.upper()} | **Цель защиты:** {tricks_to_defeat}+ вз."
    )

    progress_bar = st.progress(0.0, text="Векторизованная NumPy-генерация сдач...")

    try:
        deals = fast_numpy_generate_deals(
            fixed_seat=fixed_seat,
            fixed_hand_str=my_hand,
            filters=seat_filters,
            target_count=target_deals,
            extra_dealer_expr=custom_expr,
            progress_bar=progress_bar,
        )
        for deal in deals:
            deal.trump = contract.denom
            deal.first = lead_player
    except Exception as e:
        st.error(f"Ошибка при генерации сдач (проверьте карты, фильтры или синтаксис Dealer): {e}")
        st.stop()
    if not deals:
        st.error("Не удалось сгенерировать ни одной сдачи по заданным условиям за 10 млн попыток.")
        st.stop()
    batch_size = max(1, min(200, target_deals // 4 or 1))

    lead_stats = defaultdict(make_trick_tracker)
    dds_per_deal = []

    for i in range(0, len(deals), batch_size):
        batch = deals[i : i + batch_size]
        for results in solve_all_boards(batch):
            deal_leads = []
            for card, defense_tricks in results:
                c_str = str(card)
                lead_stats[c_str][defense_tricks] += 1
                deal_leads.append((c_str, defense_tricks))
            dds_per_deal.append(deal_leads)

        processed = min(i + batch_size, len(deals))
        pct = 0.5 + (processed / len(deals)) * 0.5
        progress_bar.progress(pct, text=f"DDS-анализ: {processed} / {len(deals)} сдач...")

    progress_bar.empty()

    st.session_state["sim_results"] = {
        "deals": deals,
        "lead_stats": dict(lead_stats),
        "dds_per_deal": dds_per_deal,
        "contract": contract,
        "fixed_seat": fixed_seat,
        "roles_map": roles_map,
        "tricks_to_defeat": tricks_to_defeat,
        "pbn_data": build_pbn_string(deals, dds_per_deal, contract) if generate_pbn else None,
    }

# =====================================================================
# ВЫВОД РЕЗУЛЬТАТОВ И ИНСПЕКТОР СДАЧ
# =====================================================================
if "sim_results" in st.session_state:
    res = st.session_state["sim_results"]
    deals = res["deals"]
    lead_stats = res["lead_stats"]
    contract = res["contract"]
    tricks_to_defeat = res["tricks_to_defeat"]
    just_made_def_tricks = tricks_to_defeat - 1
    c_name = f"{contract.level}{contract.denom.abbr}"

    st.divider()
    st.subheader(f"📊 Эффективность карт атаки ({len(deals)} сдач)")

    sorted_leads = sorted(
        lead_stats.items(),
        key=lambda item: sum(item[1][tricks_to_defeat:]) / sum(item[1]),
        reverse=True
    )

    lead_rows = []
    for card_str, tc in sorted_leads:
        total = sum(tc)
        defeated = sum(tc[tricks_to_defeat:])
        win_rate = (defeated / total) * 100
        avg_tricks = sum(t * c for t, c in enumerate(tc)) / total

        overtricks_pct = (sum(tc[:just_made_def_tricks]) / total) * 100 if just_made_def_tricks > 0 else 0.0
        just_made_pct = (tc[just_made_def_tricks] / total) * 100 if just_made_def_tricks >= 0 else 0.0
        down1_pct = (tc[tricks_to_defeat] / total) * 100
        down2_pct = (tc[tricks_to_defeat + 1] / total) * 100 if tricks_to_defeat + 1 <= 13 else 0.0
        down3plus_pct = (sum(tc[tricks_to_defeat + 2 :]) / total) * 100

        lead_rows.append({
            "Карта": card_str,
            "Посадка (%)": round(win_rate, 2),
            f"{c_name}+ (%)": round(overtricks_pct, 1),
            f"{c_name}= (%)": round(just_made_pct, 1),
            "-1 (%)": round(down1_pct, 1),
            "-2 (%)": round(down2_pct, 1),
            "-3 и > (%)": round(down3plus_pct, 1),
            "Ср. взяток защиты": round(avg_tricks, 2),
        })

    df_leads = pd.DataFrame(lead_rows)

    st.dataframe(
        df_leads,
        width="stretch",
        hide_index=True,
        column_config={
            "Посадка (%)": st.column_config.ProgressColumn(
                "Посадка (%)",
                format="%.2f%%",
                min_value=0,
                max_value=100,
            ),
        },
    )

    if res["pbn_data"]:
        st.download_button(
            label="💾 Скачать PBN-файл (для Bridge Solver Online)",
            data=res["pbn_data"],
            file_name=f"dds_{c_name}_{len(deals)}boards.pbn",
            mime="text/plain",
        )

    st.subheader("📈 Статистика сгенерированных рук")
    df_hands = build_hands_summary_df(deals, res["fixed_seat"], res["roles_map"])

    def highlight_roles(row):
        rk = row["_role_key"]
        css = ROLE_STYLES.get(rk, {}).get("row_bg", "")
        return [css] * len(row)

    styled_hands = (
        df_hands.style
        .apply(highlight_roles, axis=1)
        .format({
            "Ср. HCP": "{:.2f}",
            "Ср. ♠": "{:.2f}",
            "Ср. ♥": "{:.2f}",
            "Ср. ♦": "{:.2f}",
            "Ср. ♣": "{:.2f}",
        })
    )

    st.dataframe(
        styled_hands,
        width="stretch",
        hide_index=True,
        column_order=[
            "Игрок", "Роль", "Ср. HCP", "Ср. ♠", "Ср. ♥", "Ср. ♦", "Ср. ♣", "Топ-3 расклада (♠-♥-♦-♣)"
        ],
    )

    # =====================================================================
    # БЛОК ИНСПЕКТОРА СДАЧ (СРАВНЕНИЕ АТАК И КОМПАС)
    # =====================================================================
    st.divider()
    st.subheader("🔍 Инспектор сдач (сравнение двух карт атаки)")

    dds_list = res.get("dds_per_deal", [])
    available_cards = [row["Карта"] for row in lead_rows]

    if len(available_cards) >= 2 and dds_list:
        ic1, ic2, ic3 = st.columns([1.2, 1.2, 1.8])
        with ic1:
            card_a = st.selectbox("Карта A (наша атака)", available_cards, index=0, key="insp_card_a")
        with ic2:
            card_b = st.selectbox("Карта B (альтернатива)", available_cards, index=1, key="insp_card_b")
        with ic3:
            filter_mode = st.selectbox(
                "Фильтр сдач",
                [
                    f"Различается число взяток ({card_a} ≠ {card_b})",
                    f"{card_a} берёт БОЛЬШЕ взяток, чем {card_b}",
                    f"{card_a} САЖАЕТ, а {card_b} ВЫПУСКАЕТ",
                    f"{card_b} берёт БОЛЬШЕ взяток, чем {card_a}",
                    f"{card_b} САЖАЕТ, а {card_a} ВЫПУСКАЕТ",
                    "Все сдачи",
                ],
                index=0,
                key="insp_filter_mode"
            )

        matching_indices = []
        for idx, deal_leads in enumerate(dds_list):
            tricks_map = dict(deal_leads)
            if card_a not in tricks_map or card_b not in tricks_map:
                continue
            ta, tb = tricks_map[card_a], tricks_map[card_b]

            if filter_mode.startswith("Различается число взяток") and ta != tb:
                matching_indices.append(idx)
            elif filter_mode == "Все сдачи":
                matching_indices.append(idx)
            elif "берёт БОЛЬШЕ" in filter_mode and filter_mode.startswith(card_a) and ta > tb:
                matching_indices.append(idx)
            elif "САЖАЕТ" in filter_mode and filter_mode.startswith(card_a) and ta >= tricks_to_defeat > tb:
                matching_indices.append(idx)
            elif "берёт БОЛЬШЕ" in filter_mode and filter_mode.startswith(card_b) and tb > ta:
                matching_indices.append(idx)
            elif "САЖАЕТ" in filter_mode and filter_mode.startswith(card_b) and tb >= tricks_to_defeat > ta:
                matching_indices.append(idx)


        st.caption(f"Найдено сдач по фильтру: **{len(matching_indices)}** из {len(deals)}")

        if matching_indices:
            # Сбрасываем на первую сдачу, если при смене фильтра старый индекс выбыл
            if st.session_state.get("insp_board_select") not in matching_indices:
                st.session_state["insp_board_select"] = matching_indices[0]

            cur_pos = matching_indices.index(st.session_state["insp_board_select"])

            def go_prev_board():
                st.session_state["insp_board_select"] = matching_indices[cur_pos - 1]

            def go_next_board():
                st.session_state["insp_board_select"] = matching_indices[cur_pos + 1]

            nav_prev, nav_sel, nav_next = st.columns([1, 2.8, 1])
            with nav_prev:
                st.write("")
                st.write("")
                st.button(
                    "⬅️ Предыдущая",
                    on_click=go_prev_board,
                    disabled=(cur_pos == 0),
                    width="stretch",
                )
            with nav_sel:
                selected_board_num = st.selectbox(
                    f"Разбор сдачи ({cur_pos + 1} из {len(matching_indices)}):",
                    options=matching_indices,
                    format_func=lambda i: (
                        f"Сдача #{i + 1}  |  {card_a}: {dict(dds_list[i])[card_a]} вз. vs "
                        f"{card_b}: {dict(dds_list[i])[card_b]} вз."
                    ),
                    key="insp_board_select",
                )
            with nav_next:
                st.write("")
                st.write("")
                st.button(
                    "Следующая ➡️",
                    on_click=go_next_board,
                    disabled=(cur_pos >= len(matching_indices) - 1),
                    width="stretch",
                )

            target_deal = deals[selected_board_num]
            target_dds = dict(dds_list[selected_board_num])

            def format_suit_cards(suit_holding) -> str:
                try:
                    txt = suit_holding.to_pbn()
                    return " ".join(txt) if txt else "—"
                except Exception:
                    return " ".join(getattr(c, "abbr", str(c)) for c in suit_holding) or "—"

            def render_compass_hand(seat_code: str):
                hand = getattr(target_deal, SEAT_ATTR[seat_code])
                r_key = res["roles_map"][seat_code]
                style = ROLE_STYLES[r_key]

                suits_html = []
                for sym, attr, color in [
                    ("♠", "spades", "#1E293B"),
                    ("♥", "hearts", "#DC2626"),
                    ("♦", "diamonds", "#D97706"),
                    ("♣", "clubs", "#15803D"),
                ]:
                    cards_txt = format_suit_cards(getattr(hand, attr))
                    suits_html.append(
                        f"<div style='font-family: ui-monospace, SFMono-Regular, Menlo, monospace; "
                        f"font-size: 0.95rem; line-height: 1.35; color: #0F172A;'>"
                        f"<span style='color:{color}; font-weight:700; display:inline-block; width:16px;'>{sym}</span>"
                        f"<b>{cards_txt}</b></div>"
                    )

                role_icon = style["badge"].split()[0]
                card_html = (
                    f"<div style='border: 1.5px solid {style['border']}; background-color: #F8FAFC; "
                    f"box-shadow: 0 1px 3px rgba(0,0,0,0.06); padding: 8px 12px; border-radius: 8px;'>"
                    f"<div style='font-weight: 700; font-size: 0.92rem; color: {style['border']}; "
                    f"border-bottom: 1px solid #E2E8F0; padding-bottom: 4px; margin-bottom: 5px;'>"
                    f"{SEAT_NAMES[seat_code]} • {hcp(hand)} HCP {role_icon}</div>"
                    f"{''.join(suits_html)}</div>"
                )
                st.markdown(card_html, unsafe_allow_html=True)

            # Компактный центрированный компас
            _, compass_box, _ = st.columns([0.6, 2.8, 0.6])
            with compass_box:
                _, col_n, _ = st.columns([1, 1.15, 1])
                with col_n:
                    render_compass_hand("N")

                col_w, col_mid, col_e = st.columns([1.15, 0.9, 1.15])
                with col_w:
                    render_compass_hand("W")
                with col_mid:
                    st.markdown(
                        f"<div style='text-align:center; padding: 18px 6px; margin-top: 12px; "
                        f"background: #F1F5F9; border-radius: 8px; border: 1px dashed #94A3B8; color: #1E293B;'>"
                        f"<div style='font-size: 1.05rem; font-weight: 700;'>{contract}</div>"
                        f"<div style='font-size: 0.85rem; margin-top: 4px;'>Цель защиты:<br><b>{tricks_to_defeat}+ взяток</b></div>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )
                with col_e:
                    render_compass_hand("E")

                _, col_s, _ = st.columns([1, 1.15, 1])
                with col_s:
                    render_compass_hand("S")

            st.markdown("**Взятки защиты при любой первой атаке в этой сдаче:**")
            single_deal_rows = [
                {
                    "Карта атаки": c,
                    "Взяток защиты": t,
                    "Исход": "✅ Посадка" if t >= tricks_to_defeat else "❌ Сыгран",
                }
                for c, t in sorted(target_dds.items(), key=lambda x: x[1], reverse=True)
            ]
            st.dataframe(pd.DataFrame(single_deal_rows), width="stretch", hide_index=True)

            def build_bbo_handviewer_url(deal_obj: Deal, contr: Contract) -> str:
                def fmt_lin_hand(h):
                    return (
                        f"S{h.spades.to_pbn()}"
                        f"H{h.hearts.to_pbn()}"
                        f"D{h.diamonds.to_pbn()}"
                        f"C{h.clubs.to_pbn()}"
                    )

                md_str = f"1{fmt_lin_hand(deal_obj.south)},{fmt_lin_hand(deal_obj.west)},{fmt_lin_hand(deal_obj.north)},"
                denom_bbo = "N" if contr.denom.abbr == "N" else contr.denom.abbr
                bid_str = f"{contr.level}{denom_bbo}"

                decl_seat = PLAYER_TO_SEAT[contr.declarer]
                dealer_map = {"S": "1", "W": "2", "N": "3", "E": "4"}
                dealer_num = dealer_map[decl_seat]

                lin_payload = f"st||md|{dealer_num}{md_str[1:]}|rh||ah|Board {selected_board_num + 1}|mb|{bid_str}|mb|p|mb|p|mb|p|pg||"
                encoded = urllib.parse.quote(lin_payload)
                return f"https://bridgebase.com/tools/handviewer.html?lin={encoded}"


            btn_c1, btn_c2 = st.columns(2)
            with btn_c1:
                single_pbn = build_pbn_string([target_deal], [dds_list[selected_board_num]], contract)
                st.download_button(
                    label=f"💾 Скачать Сдачу #{selected_board_num + 1} (.pbn)",
                    data=single_pbn,
                    file_name=f"board_{selected_board_num + 1}_{c_name}.pbn",
                    mime="text/plain",
                    width="stretch",
                )
            with btn_c2:
                bbo_url = build_bbo_handviewer_url(target_deal, contract)
                st.link_button(
                    label="🃏 Открыть в BBO Handviewer",
                    url=bbo_url,
                    width="stretch",
                )


    else:
        st.info("Для сравнения нужно минимум 2 доступные карты атаки. Запустите симуляцию заново.")
