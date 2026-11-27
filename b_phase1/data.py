import csv
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

ROUTES = {"L0": ("LF",), "R0": ("RH",), "L0R0": ("LF", "RH"), "R0L0": ("RH", "LF")}
CASTERS = {"A": "CC1", "B": "CC2", "C": "CC3"}
FILES = ("出钢计划表单.xls", "工序时间信息.xlsx", "A炉.xlsx", "B炉.xlsx", "C炉.xlsx",
         "1#LF.xlsx", "3#LF.xlsx", "1#RH.xlsx", "2#RH.xlsx",
         "1#连铸.xlsx", "2#连铸.xlsx", "3#连铸.xlsx")

# Stage identifiers distinguish process milestones from physical exchanges.
EVENT_FIELDS = {
    "BOF": {"吹炼开始时间": "blow_start", "吹炼结束时间": "blow_end",
            "出钢开始时间": "tap_start", "出钢结束时间": "tap_end",
            "空罐放到转炉钢包车时间": "bof_empty_seat"},
    "LF": {"重包进站到LF精炼待机位时间": "lf_arrive", "精炼处理开始时间": "lf_start",
           "精炼处理结束时间": "lf_end", "LF重包从待机位吊起时间": "lf_pick"},
    "RH": {"重包到RH接受位时间": "rh_arrive", "脱气开始时间": "rh_start",
           "脱气结束时间": "rh_end", "重包从RH吊起时间": "rh_pick",
           "进处理位时间": "rh_position_in", "出处理位时间": "rh_position_out"},
    "CC": {"大包开浇时刻": "cast_start", "大包终浇时刻": "cast_end",
           "重包到铸机接受位座包时间": "cast_seat",
           "空包在铸机接受位吊起时间": "cast_empty_pick",
           "空罐放下过渡平车时间": "cart_out_load",
           "翻渣开始时间1": "slag_start", "翻渣结束时间1": "slag_end"},
    "main": {"出钢开始时间": "tap_start", "出钢结束时间": "tap_end", "重罐吊起时间": "bof_pick",
             "空罐放到转炉钢包车时间": "bof_empty_seat",
             "重罐落到LF待机位时间": "lf_arrive", "LF进处理位时间": "lf_start",
             "LF出处理位时间": "lf_end", "LF重罐吊起时间": "lf_pick",
             "重罐吊起至RH旋转位时间": "rh_arrive", "RH吊起时间": "rh_pick",
             "RH处理开始时间": "rh_main_start", "RH处理结束时间": "rh_main_end",
             "吊至连铸机时间": "cast_seat", "开浇时间": "cast_start", "停浇时间": "cast_end",
             "空包在连铸位吊起时间": "cast_empty_pick",
             "翻渣开始时间": "slag_start", "翻渣结束时间": "slag_end",
             "过渡平车到EF跨吊罐位时间": "cart_at_ef", "空罐放下过渡平车时间": "cart_out_load",
             "空罐放置热修位时间": "repair_in", "从热修位吊起时间": "repair_out",
             "天车将包放置在过渡平车时间": "cart_back_load", "在吊罐位起吊时间": "cart_pick"},
}
PART = {"tap_start": "BOF", "tap_end": "BOF", "bof_empty_seat": "BOF",
        **{value: family for family in ("LF", "RH", "CC") for value in EVENT_FIELDS[family].values()}}


def identifier(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def timestamp(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def unique_headers(values):
    occurrences = defaultdict(int)
    headers = []
    for i, value in enumerate(values):
        base = identifier(value) or f"column_{i + 1}"
        occurrences[base] += 1
        suffix = f"__{occurrences[base]}" if occurrences[base] > 1 else ""
        headers.append(base + suffix)
    return headers


def rows(path):
    if path.suffix.lower() == ".xls":
        import xlrd

        book = xlrd.open_workbook(path)
        try:
            for sheet in book.sheets():
                headers = unique_headers(sheet.row_values(0))
                for index in range(1, sheet.nrows):
                    cells = sheet.row(index)
                    if not any(cell.value not in (None, "") for cell in cells):
                        continue
                    data = {
                        header: xlrd.xldate_as_datetime(cell.value, book.datemode)
                        if cell.ctype == xlrd.XL_CELL_DATE else cell.value
                        for header, cell in zip(headers, cells)
                    }
                    yield sheet.name, index + 1, data
        finally:
            book.release_resources()
        return
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            if sheet.calculate_dimension() == "A1:A1":
                sheet.reset_dimensions()
            stream = sheet.values
            headers = unique_headers(next(stream))
            for index, values in enumerate(stream, 2):
                if any(v not in (None, "") for v in values):
                    yield sheet.title, index, dict(zip(headers, values))
    finally:
        book.close()


@dataclass(frozen=True)
class Plan:
    heat: str
    row: int
    sheet: str
    bof: str
    caster: str
    cast_id: str
    route: str
    melt_start: datetime | None
    melt_end: datetime | None
    lf_start: datetime | None
    lf_end: datetime | None
    rh_start: datetime | None
    rh_end: datetime | None
    cast_start: datetime | None
    cast_end: datetime | None
    version: str = ""
    plan_status: str = ""

    def stages(self):
        fields = {"LF": (self.lf_start, self.lf_end), "RH": (self.rh_start, self.rh_end)}
        return [("BOF", self.melt_start, self.melt_end),
                *((kind, *fields[kind]) for kind in ROUTES.get(self.route, ())),
                ("CC", self.cast_start, self.cast_end)]


@dataclass(frozen=True)
class Event:
    heat: str
    kind: str
    time: datetime
    family: str
    device: str
    ladle: str
    file: str
    sheet: str
    row: int
    field: str
    crane: str = ""
    weight: str = ""
    state: str = ""


def equipment(file):
    if file == "工序时间信息.xlsx":
        return "main", ""
    if file.endswith("炉.xlsx"):
        return "BOF", file[0]
    suffix = re.match(r"(\d+)#(LF|RH|连铸)", file)
    number, kind = suffix.groups()
    family = "CC" if kind == "连铸" else kind
    return family, family + number


def event_device(data, kind, actual):
    if kind in {"tap_start", "tap_end", "bof_pick", "bof_empty_seat"}:
        return identifier(data.get("转炉设备号")) or actual
    for prefix, field in (("lf", "LF设备号"), ("rh", "RH设备号"), ("cast", "连铸机设备号")):
        if kind.startswith(prefix):
            number = identifier(data.get(field))
            return ("CC" if prefix == "cast" else prefix.upper()) + number if number else actual
    if kind.startswith("repair"):
        return identifier(data.get("热修位设备号")) or actual
    return actual


def field_value(data, fields):
    return next((identifier(data.get(k)) for k in fields if identifier(data.get(k))), "")


def events_from(file, sheet, row, data, issues):
    family, device = equipment(file)
    heat = identifier(data.get("熔炼号"))
    if not heat:
        issues.append({"type": "missing_heat", "file": file, "row": row})
        return
    ladle = field_value(data, ("钢包号", "钢水罐号", "pes罐号"))
    for label, kind in EVENT_FIELDS[family].items():
        raw_time = data.get(label)
        if raw_time in ("", None):
            continue
        when = timestamp(raw_time)
        if when is None:
            issues.append({"type": "invalid_time", "file": file, "row": row, "heat": heat, "field": label})
            continue
        crane_fields = {
            "lf_arrive": ("放包天车",), "lf_pick": ("吊包天车",),
            "rh_arrive": ("放包天车",), "rh_pick": ("吊包天车",),
            "cast_seat": ("放包天车",), "cast_empty_pick": ("吊包天车",),
            "slag_start": ("翻渣天车1",),
        }.get(kind, ())
        weight_fields = {
            "bof_pick": ("钢包车上重包重量",),
            "lf_arrive": ("进入重量",), "lf_pick": ("离开重量",),
            "rh_arrive": ("进入重量",), "rh_pick": ("RH起吊重包重量",),
            "cast_seat": ("铸机接受位重包放下重量",),
            "cast_empty_pick": ("铸机接受位空包吊起重量",),
        }.get(kind, ())
        yield Event(heat, kind, when, family, event_device(data, kind, device), ladle,
                    file, sheet, row, label, field_value(data, crane_fields), field_value(data, weight_fields),
                    field_value(data, ("工作状态",)))


def load_data(directory):
    root = Path(directory)
    plans, events, issues, equipment_rows = [], [], [], []
    for filename in FILES:
        for sheet, row, data in rows(root / filename):
            if filename != FILES[0]:
                events.extend(events_from(filename, sheet, row, data, issues))
                if filename != FILES[1]:
                    equipment_rows.append({
                        "file": filename, "sheet": sheet, "row": row,
                        "heat": identifier(data.get("熔炼号")),
                        "ladle": field_value(data, ("钢包号", "钢水罐号", "pes罐号")),
                        "tap_crane": field_value(data, ("炉后吊包天车",)),
                        "place_crane": field_value(data, ("放包天车", "炉后放包天车")),
                        "pick_crane": field_value(data, ("吊包天车",)),
                        "slag_crane": field_value(data, ("翻渣天车1",)),
                        "empty_weight": field_value(data, ("钢水罐空罐重量", "铸机接受位空包吊起重量")),
                        "heavy_weight": field_value(data, ("钢水罐出钢重量", "进入重量", "铸机接受位重包放下重量")),
                    })
                continue
            heat = identifier(data.get("熔炼号"))
            if heat in ("", "-2"):
                issues.append({"type": "plan_placeholder", "file": filename, "row": row, "heat": heat})
                continue
            text = lambda key: identifier(data.get(key))
            time = lambda key: timestamp(data.get(key))
            plans.append(Plan(heat, row, sheet, text("转炉设备号"),
                              CASTERS.get(text("连铸机号"), text("连铸机号")), text("连连浇号"),
                              text("精炼路径"), time("转炉开始时间"), time("转炉结束时间"),
                              time("精炼1时间"), time("精炼2时间"), time("精炼3时间"), time("精炼4时间"),
                              time("浇铸开始时间"), time("浇铸结束时间"), text("计划号"), text("计划状态")))
    return plans, events, issues, equipment_rows


def link_events(events):
    index = defaultdict(list)
    links = []
    for event in events:
        if event.family != "main":
            index[(event.heat, event.kind)].append(event)
    for main in events:
        if main.family != "main" or main.kind not in PART:
            continue
        candidates = [
            event for event in index[(main.heat, main.kind)]
            if (not main.device or main.device == event.device)
            and (not main.ladle or not event.ladle or main.ladle == event.ladle)
        ]
        exact = [event for event in candidates if event.time == main.time]
        links.append({
            "heat": main.heat, "event": main.kind, "main_row": main.row,
            "main_time": main.time, "status": "matched" if len(exact) == 1 else (
                "ambiguous" if len(exact) > 1 else "time_mismatch" if candidates else "missing"),
            "matched_file": exact[0].file if len(exact) == 1 else "",
            "matched_row": exact[0].row if len(exact) == 1 else "",
            "candidate_rows": ";".join(f"{e.file}:{e.row}" for e in (exact or candidates)),
        })
    return links


def write_csv(path, records, fieldnames=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [asdict(record) if not isinstance(record, dict) else record for record in records]
    fields = tuple(dict.fromkeys([*fieldnames, *(key for row in data for key in row)]))
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(data)
