import urllib.parse
import json
import re
from collections import defaultdict, Counter
from pathlib import Path

import pandas as pd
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
            seat_attr = SEAT_ATTR[seat]
            templated_expr = re.sub(
                rf"\bd\.{seat_attr}\b",
                f"d.{{{role_key}}}",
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
# ИНТЕРФЕЙС: БЛОК 3. УНИКАЛЬНЫЕ УСЛОВИЯ НА PYTHON И ЗАПУСК
# =====================================================================
with st.expander("3. Дополнительное условие на Python (для сложных/межмастных правил)", expanded=False):
    custom_expr = st.text_area(
        "Доступны: d.north, d.south, d.east, d.west, .spades, .hearts, .diamonds, .clubs, hcp(), is_balanced(), controls(), losers()",
        value="",
        placeholder="Например: (len(d.north.clubs) >= 5 or len(d.north.diamonds) >= 5)",
        height=85,
        key="custom_python_expr"
    )

run_btn = st.button("🚀 Запустить генерацию и DDS-анализ", type="primary", width="stretch")


# =====================================================================
# КОМПИЛЯЦИЯ ЕДИНОЙ ФУНКЦИИ ПРОВЕРКИ СДАЧИ
# =====================================================================
def create_condition_fn(filters: dict, expr: str):
    parsed_filters = {}
    for seat, flt in filters.items():
        if flt is None:
            parsed_filters[seat] = None
            continue
        parsed_suits = {}
        for s_attr, s_rule in flt["suits"].items():
            req_ranks = parse_required_ranks(s_rule["cards_raw"])
            parsed_suits[s_attr] = {
                "len": s_rule["len"],
                "hcp": s_rule["hcp"],
                "ranks": req_ranks,
            }
        parsed_filters[seat] = {
            "hcp": flt["hcp"],
            "ctrl": flt["ctrl"],
            "ltc": flt["ltc"],
            "bal": flt["bal"],
            "suits": parsed_suits,
        }

    compiled_code = compile(expr.strip(), "<custom_filter>", "eval") if expr.strip() else None
    eval_globals = {
        "__builtins__": {},
        "hcp": hcp,
        "is_balanced": is_balanced,
        "controls": controls,
        "losers": losers,
        "len": len,
        "min": min,
        "max": max,
        "sum": sum,
    }

    def condition(d: Deal) -> bool:
        for seat, flt in parsed_filters.items():
            if flt is None:
                continue

            hand = getattr(d, SEAT_ATTR[seat])

            if not (flt["hcp"][0] <= hcp(hand) <= flt["hcp"][1]):
                return False

            if flt["bal"] == "Только ровный" and not is_balanced(hand):
                return False
            if flt["bal"] == "Только неровный" and is_balanced(hand):
                return False

            if flt["ctrl"] != (0, 12):
                if not (flt["ctrl"][0] <= controls(hand) <= flt["ctrl"][1]):
                    return False
            if flt["ltc"] != (0, 12):
                if not (flt["ltc"][0] <= losers(hand) <= flt["ltc"][1]):
                    return False

            for s_attr, s_rule in flt["suits"].items():
                suit_cards = getattr(hand, s_attr)

                if not (s_rule["len"][0] <= len(suit_cards) <= s_rule["len"][1]):
                    return False

                if s_rule["hcp"] != (0, 10):
                    if not (s_rule["hcp"][0] <= hcp(suit_cards) <= s_rule["hcp"][1]):
                        return False

                if s_rule["ranks"]:
                    for req_rank in s_rule["ranks"]:
                        if req_rank not in suit_cards:
                            return False

        if compiled_code is not None:
            return bool(eval(compiled_code, eval_globals, {"d": d}))

        return True

    return condition

# =====================================================================
# ВЫПОЛНЕНИЕ СИМУЛЯЦИИ
# =====================================================================
if run_btn:
    try:
        contract = parse_contract(contract_str)
        predeal = make_predeal(my_seat, my_hand)
        condition_fn = create_condition_fn(seat_filters, custom_expr)
    except Exception as e:
        st.error(f"Ошибка в настройках, картах или синтаксисе условия: {e}")
        st.stop()

    lead_player = contract.declarer.lho
    fixed_seat = my_seat if my_hand.strip() else None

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

    progress_bar = st.progress(0.0, text="Генерация сдач...")
    deals = []
    batch_size = max(1, min(200, target_deals // 10 or 1))

    try:
        for deal in generate_deals(condition_fn, predeal=predeal, produce=target_deals, max_attempts=10_000_000):
            deal.trump = contract.denom
            deal.first = lead_player
            deals.append(deal)

            if len(deals) % batch_size == 0 or len(deals) == target_deals:
                pct = (len(deals) / target_deals) * 0.5
                progress_bar.progress(pct, text=f"Сгенерировано {len(deals)} / {target_deals} сдач...")
    except Exception as e:
        st.error(f"Ошибка при генерации сдач (возможно, фильтры противоречат друг другу): {e}")
        st.stop()

    if not deals:
        st.error("Не удалось сгенерировать ни одной сдачи по заданным условиям.")
        st.stop()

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
                    use_container_width=True,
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
                    use_container_width=True,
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
            st.dataframe(pd.DataFrame(single_deal_rows), use_container_width=True, hide_index=True)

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
                    use_container_width=True,
                )
            with btn_c2:
                bbo_url = build_bbo_handviewer_url(target_deal, contract)
                st.link_button(
                    label="🃏 Открыть в BBO Handviewer",
                    url=bbo_url,
                    use_container_width=True,
                )


    else:
        st.info("Для сравнения нужно минимум 2 доступные карты атаки. Запустите симуляцию заново.")
