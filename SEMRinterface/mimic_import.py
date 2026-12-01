"""Write a Simple EMR study folder from a local MIMIC-IV extract.

One ``icu.icustays`` row becomes ``cases_all/<stay_id>/`` in the demo chart
shape. Chart JSON stays on disk; ``load_resources`` then imports the windows
and the assignment. This module does not download MIMIC-IV.

Naive MIMIC timestamps are read as America/Chicago, the app timezone.
Hospital labs replace the same item copied into ``chartevents``. Medication
points prefer ``inputevents``, then a given eMAR dose, then one
``prescriptions`` point. Notes are discharge and radiology only; with no
Note-module files the note document is ``{}``.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import html
import json
import os
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

APP_ZONE = ZoneInfo("America/Chicago")
INCH_TO_CM = 2.54
LB_TO_KG = 0.45359237

USER_ID_RE = re.compile(r"[A-Za-z0-9_]+")
CASE_ID_RE = re.compile(r"[A-Za-z0-9_\-]+")

PHYSIO_GROUPS = ["Vitals", "Ventilator"]
MED_GROUPS = [
    "IV",
    "By_Mouth",
    "subQ",
    "IV_Push",
    "Home_Medication",
    "Duotube",
    "Each_Nostril",
    "SwishandSpit",
    "Miscellaneous",
    "Right_Eye",
    "Both_Eyes",
    "IVPB",
    "Topically",
    "Per_Rectum",
    "Other_Route",
]
LAB_GROUPS = [
    "Blood_Gases",
    "Basic_Chemistry",
    "Other_Chemistry",
    "Fluid_Chemistry",
    "Fluid_Differential",
    "Lipid_Chemistry",
    "Liver_Function",
    "Cardiac_Enzymes",
    "Endocrine_Chemistry",
    "Immunology",
    "CBC",
    "Differential",
    "Blood_Smear",
    "Coags",
    "Urinalysis",
    "Urine_Toxicology",
    "Drug_Levels",
    "CSF",
    "Other",
]
NOTE_GROUPS = [
    "Discharge",
    "Progress_Note",
    "HandP",
    "OP",
    "ECHO",
    "RAD",
    "EKG",
    "Micro",
    "Procedures",
]

CHART_GROUPS = {
    "routine vital signs": "Vitals",
    "vital signs": "Vitals",
    "hemodynamics": "Vitals",
    "respiratory": "Ventilator",
    "ventilation": "Ventilator",
    "labs": "Other",
    "general": "Vitals",
}

ROUTE_TOKENS = {
    "iv": "IV",
    "iv drip": "IV",
    "intravenous": "IV",
    "iv infusion": "IV",
    "po": "By_Mouth",
    "po/ng": "By_Mouth",
    "oral": "By_Mouth",
    "ng": "By_Mouth",
    "og": "By_Mouth",
    "po/ng/og": "By_Mouth",
    "sc": "subQ",
    "sq": "subQ",
    "subq": "subQ",
    "subcutaneous": "subQ",
    "subcut": "subQ",
    "iv push": "IV_Push",
    "ivpb": "IVPB",
    "pr": "Per_Rectum",
    "per rectum": "Per_Rectum",
    "topical": "Topically",
    "topically": "Topically",
    "ou": "Both_Eyes",
    "od": "Right_Eye",
    "both eyes": "Both_Eyes",
    "right eye": "Right_Eye",
    "each nostril": "Each_Nostril",
}

NOTE_GROUP = {"DS": "Discharge", "AD": "Discharge", "RR": "RAD", "AR": "RAD"}
NOTE_LABEL = {"DS": "Discharge summary", "AD": "AD", "RR": "RR", "AR": "AR"}

OMR_HEIGHT = {"height (inches)", "height"}
OMR_WEIGHT = {"weight (lbs)", "weight"}
OMR_BMI = {"bmi (kg/m2)", "bmi"}

ICU_TABLES = ("icustays", "chartevents", "d_items", "inputevents")
HOSP_TABLES = (
    "patients",
    "admissions",
    "labevents",
    "d_labitems",
    "prescriptions",
    "emar",
    "emar_detail",
    "omr",
)
NOTE_TABLES = ("discharge", "radiology")


class MimicImportError(Exception):
    """The extract could not be written. Nothing is downloaded."""


class Stay(object):
    def __init__(self, stay_id, subject_id, hadm_id, intime, outtime):
        self.stay_id = stay_id
        self.subject_id = subject_id
        self.hadm_id = hadm_id
        self.intime = intime
        self.outtime = outtime
        self.select_max = outtime
        self.chart = defaultdict(list)
        self.labs = defaultdict(list)
        self.inputs = defaultdict(list)
        self.emar = []
        self.prescriptions = []
        self.note_rows = []
        self.patientweight = None
        self.weight_time = None
        self.gender = ""
        self.anchor_age = None
        self.anchor_year = None
        self.race = ""
        self.admittime = None
        self.age = None


def admission_age(anchor_age, anchor_year, admittime):
    """Age at admission from anchor_age, plus years after anchor_year.

    MIMIC stores 91 when the age is over 89. A computed age past 89 is
    returned as 91 for the same reason.
    """
    try:
        base = int(anchor_age)
    except (TypeError, ValueError):
        return None
    age = base
    if anchor_year not in (None, "") and admittime is not None:
        try:
            age = base + (admittime.year - int(anchor_year))
        except (TypeError, ValueError):
            age = base
    if age < 0:
        age = base
    if base >= 91 or age > 89:
        return 91
    return age


def parse_mimic_time(value):
    """Parse a naive MIMIC timestamp as America/Chicago."""
    text = (value or "").strip()
    if not text:
        return None
    if "." in text:
        text = text.split(".", 1)[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=APP_ZONE)
        except ValueError:
            continue
    return None


def to_epoch_ms(when):
    return int(when.timestamp() * 1000)


def parse_float(value):
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_dose(value):
    """First number in a dose string. ``1,000 mg`` is 1000. Words are skipped."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0))


def dose_was_given(event_txt):
    """True when an eMAR event_txt means a dose was given."""
    text = " ".join((event_txt or "").strip().lower().split())
    if not text:
        return False
    if "not given" in text or "not confirmed" in text:
        return False
    if text in {"stopped", "removed", "flushed", "delayed", "held"}:
        return False
    if "administer" in text:
        return True
    return text in {"confirmed", "applied", "complete", "completed"}


def json_number(value):
    number = round(float(value), 6)
    if number.is_integer():
        return int(number)
    return number


def round_measure(value):
    if value is None:
        return None
    return json_number(round(float(value), 1))


def as_id(value):
    text = (value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+", text):
        return str(int(text))
    try:
        number = float(text)
    except ValueError:
        return None
    if not number.is_integer():
        return None
    return str(int(number))


def norm_name(value):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).split())


def dash_free_key(raw):
    return re.sub(r"[^A-Za-z0-9_]+", "_", str(raw or "")).strip("_")


def stay_sort_key(stay_id):
    if str(stay_id).isdigit():
        return (0, int(stay_id))
    return (1, str(stay_id))


def in_window(when, start, end):
    return start <= when <= end


def med_route(raw):
    key = " ".join((raw or "").strip().lower().split())
    return ROUTE_TOKENS.get(key, "Other_Route")


def route_from_order_category(name):
    text = (name or "").strip().lower()
    if "non iv" in text or "oral" in text or "enteral" in text or "gastric" in text:
        return "By_Mouth"
    if "subq" in text or "subcutaneous" in text or "insulin (non iv)" in text:
        return "subQ"
    if any(token in text for token in ("drip", "fluid", "bolus", "blood", "iv", "parenteral")):
        return "IV"
    return "Other_Route"


def chart_group(category):
    key = " ".join((category or "").strip().lower().split())
    if key in CHART_GROUPS:
        return CHART_GROUPS[key]
    if "vent" in key or "respir" in key:
        return "Ventilator"
    if "vital" in key:
        return "Vitals"
    return "Vitals"


def lab_group(category, fluid):
    cat = " ".join((category or "").strip().lower().split())
    flu = " ".join((fluid or "").strip().lower().split())
    if flu == "csf" or cat == "csf":
        return "CSF"
    if "blood gas" in cat:
        return "Blood_Gases"
    if cat in {"coagulation", "coags"}:
        return "Coags"
    if cat in {"hematology", "cbc"}:
        return "CBC"
    if cat == "chemistry":
        if flu == "urine":
            return "Urinalysis"
        if flu in {"blood", "serum", "plasma", ""}:
            return "Basic_Chemistry"
        return "Fluid_Chemistry"
    if "urine" in flu:
        return "Urinalysis"
    return "Other"


def short_label(text, fallback, limit=40):
    name = " ".join((text or "").split()) or fallback
    if len(name) <= limit:
        return name
    return name[: limit - 3].rstrip() + "..."


def find_table(root, table, folders):
    for folder in folders:
        base = os.path.join(root, folder) if folder else root
        for name in (table + ".csv", table + ".csv.gz"):
            path = os.path.join(base, name)
            if os.path.isfile(path):
                return path
    return None


def table_path(root, table):
    if table in ICU_TABLES:
        return find_table(root, table, ("icu", ""))
    if table in HOSP_TABLES:
        return find_table(root, table, ("hosp", ""))
    if table in NOTE_TABLES:
        return find_table(root, table, ("note", ""))
    return find_table(root, table, ("",))


def clean_row(raw):
    if not raw:
        return None
    cleaned = {}
    any_value = False
    for key, value in raw.items():
        if key is None:
            continue
        name = key.strip().lower()
        if not name:
            continue
        text = value.strip() if isinstance(value, str) else ""
        if text:
            any_value = True
        cleaned[name] = text
    if not any_value:
        return None
    return cleaned


def iter_rows(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
        for raw in csv.DictReader(handle):
            cleaned = clean_row(raw)
            if cleaned:
                yield cleaned


def load_rows(path):
    if not path:
        return []
    return list(iter_rows(path))


def index_by_id(rows, field):
    indexed = {}
    for row in rows:
        key = as_id(row.get(field))
        if key:
            indexed[key] = row
    return indexed


def write_json(path, payload):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")


def allocate_key(base, used):
    key = base or "med"
    if key not in used:
        used.add(key)
        return key
    number = 2
    while "%s_%s" % (key, number) in used:
        number += 1
    allocated = "%s_%s" % (key, number)
    used.add(allocated)
    return allocated


def numeric_zones(band):
    low, high = band
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return [
            {"color": "#00CCFF", "value": low},
            {"color": "#33CC33", "value": high},
            {"color": "#BF0B23"},
        ]
    return [{"color": "#000000"}]


def first_unit(points, fallback=""):
    for point in sorted(points, key=lambda item: item["t"]):
        if point.get("uom"):
            return point["uom"]
    return fallback or ""


def first_band(points):
    for point in sorted(points, key=lambda item: item["t"]):
        if point.get("low") is not None and point.get("high") is not None:
            return [json_number(point["low"]), json_number(point["high"])]
    return ["", ""]


def dictionary_band(meta):
    low = parse_float(meta.get("lownormalvalue"))
    high = parse_float(meta.get("highnormalvalue"))
    if low is None or high is None:
        return ["", ""]
    return [json_number(low), json_number(high)]


def observation_object(points, display, units, band):
    ordered = sorted(points, key=lambda item: item["t"])
    numeric = [point for point in ordered if point.get("valuenum") is not None]
    if numeric:
        ys = [point["valuenum"] for point in numeric]
        return {
            "display_text": display,
            "units": units,
            "y_axis_ranges": [json_number(min(ys)), json_number(max(ys))],
            "discrete_nominal_to_yIndex": [],
            "numeric_lab_data": [
                {
                    "zones": numeric_zones(band),
                    "marker": {"symbol": "circle"},
                    "data": [[point["t"], json_number(point["valuenum"])] for point in numeric],
                    "name": "numeric_values",
                }
            ],
            "discrete_lab_data": [],
        }
    labels = []
    index = {}
    data = []
    for point in ordered:
        text = point.get("text") or ""
        if not text:
            continue
        if text not in index:
            index[text] = len(labels)
            labels.append(text)
        data.append([point["t"], index[text]])
    if not data:
        return None
    return {
        "display_text": display,
        "units": units,
        "y_axis_ranges": [0, max(index.values()) if index else 0],
        "discrete_nominal_to_yIndex": labels,
        "numeric_lab_data": [],
        "discrete_lab_data": [
            {
                "color": "#000000",
                "marker": {"symbol": "square"},
                "data": data,
                "name": "discrete_values",
            }
        ],
    }


def remember_catalog(catalog, key, display, original, group, units, band, y_range):
    entry = catalog.get(key)
    if entry is None:
        catalog[key] = {
            "display_group": group,
            "display_name": display,
            "dflt_normal_ranges": band,
            "dflt_y_axis_ranges": [y_range[0], y_range[1]],
            "original_name": original,
            "units": units,
        }
        return
    if entry["dflt_normal_ranges"] == ["", ""] and band != ["", ""]:
        entry["dflt_normal_ranges"] = band
    if not entry["units"] and units:
        entry["units"] = units
    entry["dflt_y_axis_ranges"] = [
        min(entry["dflt_y_axis_ranges"][0], y_range[0]),
        max(entry["dflt_y_axis_ranges"][1], y_range[1]),
    ]


def build_observations(stay, items, labitems, variables):
    lab_ids = set(stay.labs)
    lab_labels = set()
    for itemid in stay.labs:
        label = norm_name((labitems.get(itemid) or {}).get("label"))
        if label:
            lab_labels.add(label)

    observations = {}
    for itemid, points in stay.labs.items():
        meta = labitems.get(itemid) or {}
        display = short_label(meta.get("label"), itemid)
        original = (meta.get("label") or "").strip() or itemid
        band = first_band(points)
        units = first_unit(points, "")
        obj = observation_object(points, display, units, band)
        if obj is None:
            continue
        observations[itemid] = obj
        remember_catalog(
            variables,
            itemid,
            display,
            original,
            lab_group(meta.get("category"), meta.get("fluid")),
            units,
            band,
            obj["y_axis_ranges"],
        )

    for itemid, points in stay.chart.items():
        meta = items.get(itemid) or {}
        if (meta.get("param_type") or "").strip().lower() in {"date", "datetime"}:
            continue
        label = norm_name(meta.get("label"))
        abbr = norm_name(meta.get("abbreviation"))
        if itemid in lab_ids or (label and label in lab_labels) or (abbr and abbr in lab_labels):
            continue
        display = short_label(meta.get("abbreviation") or meta.get("label"), itemid)
        original = (meta.get("label") or "").strip() or display
        band = dictionary_band(meta)
        units = first_unit(points, meta.get("unitname") or "")
        obj = observation_object(points, display, units, band)
        if obj is None:
            continue
        observations[itemid] = obj
        remember_catalog(
            variables,
            itemid,
            display,
            original,
            chart_group(meta.get("category")),
            units,
            band,
            obj["y_axis_ranges"],
        )
    return {key: observations[key] for key in sorted(observations, key=stay_sort_key)}


def medication_object(display, points):
    ordered = sorted(points, key=lambda item: item["t"])
    ys = [point["y"] for point in ordered]
    return {
        "display_text": display,
        "y_axis_ranges": [json_number(min(ys)), json_number(max(ys))],
        "med_data": [
            {
                "color": "#000000",
                "marker": {"symbol": "circle"},
                "data": [[point["t"], json_number(point["y"])] for point in ordered],
                "name": "medication_data",
            }
        ],
    }


def build_medications(stay, items, meds_catalog):
    medications = {}
    used = set()
    input_names = set()

    for itemid in sorted(stay.inputs, key=stay_sort_key):
        points = stay.inputs[itemid]
        if not points:
            continue
        meta = items.get(itemid) or {}
        label = (meta.get("label") or "").strip() or itemid
        abbreviation = (meta.get("abbreviation") or "").strip()
        for raw in (label, abbreviation):
            name = norm_name(raw)
            if name:
                input_names.add(name)
        display = short_label(abbreviation or label, itemid)
        key = allocate_key(itemid, used)
        medications[key] = medication_object(display, points)
        if key not in meds_catalog:
            meds_catalog[key] = {
                "med_route": points[0]["route"],
                "display_name": display,
                "original_name": label,
            }

    grouped = defaultdict(list)
    for event in stay.emar:
        name = norm_name(event["name"])
        if not name or name in input_names:
            continue
        grouped[name].append(event)
    given_names = set(grouped)
    for name in sorted(grouped):
        events = grouped[name]
        display = short_label(events[0]["name"], "Medication")
        key = allocate_key(dash_free_key(events[0]["name"]), used)
        medications[key] = medication_object(display, events)
        if key not in meds_catalog:
            meds_catalog[key] = {
                "med_route": events[0]["route"],
                "display_name": display,
                "original_name": events[0]["name"],
            }

    prescriptions = defaultdict(list)
    for order in stay.prescriptions:
        name = norm_name(order["name"])
        if not name or name in input_names or name in given_names:
            continue
        prescriptions[name].append(order)
    for name in sorted(prescriptions):
        orders = prescriptions[name]
        display = short_label(orders[0]["name"], "Medication")
        key = allocate_key(dash_free_key(orders[0]["name"]), used)
        medications[key] = medication_object(display, orders)
        if key not in meds_catalog:
            meds_catalog[key] = {
                "med_route": orders[0]["route"],
                "display_name": display,
                "original_name": orders[0]["name"],
            }
    return {key: medications[key] for key in sorted(medications, key=stay_sort_key)}


def notes_object(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["group"]].append(row)
    result = {}
    for group in sorted(grouped):
        items = sorted(grouped[group], key=lambda row: (row["js_time"], row["note_id"]))
        result[group] = []
        for index, row in enumerate(items):
            result[group].append(
                {
                    "date": row["date"],
                    "text": row["text"],
                    "js_time": row["js_time"],
                    "upk": index,
                    "type": row["type"],
                }
            )
    return result


def closest_omr(rows, names, admittime):
    chosen = None
    best = None
    admit_date = admittime.date() if admittime is not None else None
    for row in rows:
        if row["name"] not in names:
            continue
        value = parse_float(row["value"])
        if value is None:
            continue
        day = row["date"]
        if isinstance(day, datetime):
            day = day.date()
        seq = row["seq"]
        if admit_date is None or day is None:
            rank = (10 ** 9, 1, -seq)
        else:
            delta = (day - admit_date).days
            rank = (abs(delta), 0 if delta <= 0 else 1, -seq)
        if best is None or rank < best:
            best = rank
            chosen = value
    return chosen


def anthropometrics(stay, omr_rows):
    inches = closest_omr(omr_rows, OMR_HEIGHT, stay.admittime)
    pounds = closest_omr(omr_rows, OMR_WEIGHT, stay.admittime)
    bmi = closest_omr(omr_rows, OMR_BMI, stay.admittime)
    height_cm = None if inches is None else inches * INCH_TO_CM
    weight_kg = None if pounds is None else pounds * LB_TO_KG
    if stay.patientweight is not None:
        weight_kg = stay.patientweight
    if bmi is None and height_cm and weight_kg:
        meters = height_cm / 100.0
        if meters:
            bmi = weight_kg / (meters * meters)
    return round_measure(height_cm), round_measure(weight_kg), round_measure(bmi)


def demographics_for(stay, omr_by_subject, include_measures):
    height, weight, bmi = anthropometrics(stay, omr_by_subject.get(stay.subject_id, []))
    payload = {
        "id": int(stay.subject_id),
        "age": stay.age,
        "sex": stay.gender,
        "race": stay.race,
    }
    if include_measures:
        payload["height"] = height
        payload["weight"] = weight
        payload["bmi"] = bmi
    return payload


def windows_for(stay):
    return [
        {
            "min_t": to_epoch_ms(stay.intime),
            "max_t": to_epoch_ms(stay.outtime),
            "check_boxes": 0,
            "instruction_set": "familiar",
        },
        {
            "min_t": to_epoch_ms(stay.intime),
            "max_t": to_epoch_ms(stay.select_max),
            "check_boxes": 1,
            "instruction_set": "select",
        },
    ]


def pick_detail(rows):
    parsed = []
    for row in rows:
        dose = parse_dose(row.get("dose_given"))
        if dose is None:
            continue
        ordinal = (row.get("parent_field_ordinal") or "").strip()
        parsed.append((0 if ordinal else 1, row, dose))
    if not parsed:
        return None, None
    parsed.sort(key=lambda item: item[0])
    return parsed[0][1], parsed[0][2]


def note_from_row(row):
    kind = (row.get("note_type") or "").strip().upper()
    group = NOTE_GROUP.get(kind)
    when = parse_mimic_time(row.get("charttime"))
    if group is None or when is None:
        return None
    return {
        "group": group,
        "note_id": (row.get("note_id") or "").strip(),
        "hadm_id": as_id(row.get("hadm_id")),
        "when": when,
        "date": when.strftime("%m/%d/%Y"),
        "text": html.escape(row.get("text") or "", quote=True),
        "js_time": to_epoch_ms(when),
        "type": NOTE_LABEL.get(kind, kind),
    }


def load_omr(path):
    by_subject = defaultdict(list)
    for row in load_rows(path):
        subject = as_id(row.get("subject_id"))
        if not subject:
            continue
        try:
            seq = int(float(row.get("seq_num") or 0))
        except ValueError:
            seq = 0
        by_subject[subject].append(
            {
                "name": " ".join((row.get("result_name") or "").strip().lower().split()),
                "value": row.get("result_value") or "",
                "date": parse_mimic_time(row.get("chartdate")),
                "seq": seq,
            }
        )
    return by_subject


def build_stays(root, wanted, warnings):
    icu_path = table_path(root, "icustays")
    patients_path = table_path(root, "patients")
    admissions_path = table_path(root, "admissions")
    if not icu_path:
        raise MimicImportError("icustays.csv was not found under %s." % root)
    if not patients_path or not admissions_path:
        raise MimicImportError("patients.csv and admissions.csv are required.")

    patients = index_by_id(load_rows(patients_path), "subject_id")
    admissions = {}
    for row in load_rows(admissions_path):
        hadm = as_id(row.get("hadm_id"))
        if not hadm:
            continue
        admissions[hadm] = {
            "subject_id": as_id(row.get("subject_id")),
            "admittime": parse_mimic_time(row.get("admittime")),
            "dischtime": parse_mimic_time(row.get("dischtime")),
            "race": (row.get("race") or "").strip(),
        }

    stays = []
    seen = set()
    for row in load_rows(icu_path):
        stay_id = as_id(row.get("stay_id"))
        subject_id = as_id(row.get("subject_id"))
        hadm_id = as_id(row.get("hadm_id"))
        if not stay_id or not subject_id or not hadm_id:
            continue
        if stay_id in seen:
            warnings.append("Duplicate stay_id %s was skipped." % stay_id)
            continue
        if not CASE_ID_RE.fullmatch(stay_id) or len(stay_id) > 100:
            warnings.append("stay_id %s cannot be a case id." % stay_id)
            continue
        patient = patients.get(subject_id)
        admission = admissions.get(hadm_id)
        intime = parse_mimic_time(row.get("intime"))
        outtime = parse_mimic_time(row.get("outtime"))
        if patient is None or admission is None or intime is None or outtime is None:
            warnings.append("Stay %s is missing a patient, admission, or interval." % stay_id)
            continue
        if outtime < intime:
            outtime = intime
        age = admission_age(patient.get("anchor_age"), patient.get("anchor_year"), admission["admittime"])
        if age is None:
            warnings.append("Stay %s has no anchor_age." % stay_id)
            continue
        stay = Stay(stay_id, subject_id, hadm_id, intime, outtime)
        stay.gender = (patient.get("gender") or "").strip()
        stay.anchor_age = patient.get("anchor_age")
        stay.anchor_year = patient.get("anchor_year")
        stay.race = admission["race"]
        stay.admittime = admission["admittime"]
        stay.age = age
        stays.append(stay)
        seen.add(stay_id)

    if not stays:
        raise MimicImportError("icustays.csv has no usable stays.")

    by_hadm = defaultdict(list)
    for stay in stays:
        by_hadm[stay.hadm_id].append(stay)
    for group in by_hadm.values():
        last = max(group, key=lambda item: (item.outtime, stay_sort_key(item.stay_id)))
        disch = admissions[last.hadm_id]["dischtime"]
        if disch is not None and disch > last.outtime:
            last.select_max = disch

    if wanted is not None:
        present = {stay.stay_id for stay in stays}
        for stay_id in sorted(wanted, key=stay_sort_key):
            if stay_id not in present:
                warnings.append("stay_id %s is not in icustays." % stay_id)
        stays = [stay for stay in stays if stay.stay_id in wanted]
        if not stays:
            raise MimicImportError("No icustays rows matched the requested stay ids.")

    stays.sort(key=lambda item: stay_sort_key(item.stay_id))
    return stays


def add_chart_and_inputs(root, stays, items):
    by_id = {stay.stay_id: stay for stay in stays}
    chart_path = table_path(root, "chartevents")
    if chart_path:
        for row in iter_rows(chart_path):
            stay = by_id.get(as_id(row.get("stay_id")))
            itemid = as_id(row.get("itemid"))
            when = parse_mimic_time(row.get("charttime"))
            if stay is None or itemid is None or when is None:
                continue
            if not in_window(when, stay.intime, stay.outtime):
                continue
            meta = items.get(itemid) or {}
            if (meta.get("param_type") or "").strip().lower() in {"date", "datetime"}:
                continue
            valuenum = parse_float(row.get("valuenum"))
            text = (row.get("value") or "").strip()
            if valuenum is None and not text:
                continue
            stay.chart[itemid].append(
                {
                    "t": to_epoch_ms(when),
                    "valuenum": valuenum,
                    "text": text,
                    "uom": (row.get("valueuom") or "").strip(),
                }
            )

    input_path = table_path(root, "inputevents")
    if not input_path:
        return
    for row in iter_rows(input_path):
        stay = by_id.get(as_id(row.get("stay_id")))
        itemid = as_id(row.get("itemid"))
        when = parse_mimic_time(row.get("starttime"))
        if stay is None or itemid is None or when is None:
            continue
        if not in_window(when, stay.intime, stay.outtime):
            continue
        weight = parse_float(row.get("patientweight"))
        if weight is not None and (stay.weight_time is None or when < stay.weight_time):
            stay.patientweight = weight
            stay.weight_time = when
        rate = parse_float(row.get("rate"))
        amount = parse_float(row.get("amount"))
        dose = rate if rate is not None else amount
        if dose is None:
            continue
        stay.inputs[itemid].append(
            {
                "t": to_epoch_ms(when),
                "y": dose,
                "route": route_from_order_category(row.get("ordercategoryname")),
            }
        )


def add_labs(root, stays):
    path = table_path(root, "labevents")
    if not path:
        return
    by_hadm = defaultdict(list)
    by_subject = defaultdict(list)
    for stay in stays:
        by_hadm[stay.hadm_id].append(stay)
        by_subject[stay.subject_id].append(stay)
    for row in iter_rows(path):
        itemid = as_id(row.get("itemid"))
        when = parse_mimic_time(row.get("charttime"))
        if itemid is None or when is None:
            continue
        hadm = as_id(row.get("hadm_id"))
        if hadm:
            candidates = by_hadm.get(hadm, [])
        else:
            candidates = by_subject.get(as_id(row.get("subject_id")), [])
        valuenum = parse_float(row.get("valuenum"))
        text = (row.get("value") or "").strip()
        if valuenum is None and not text:
            continue
        point = {
            "t": to_epoch_ms(when),
            "valuenum": valuenum,
            "text": text,
            "uom": (row.get("valueuom") or "").strip(),
            "low": parse_float(row.get("ref_range_lower")),
            "high": parse_float(row.get("ref_range_upper")),
        }
        for stay in candidates:
            if in_window(when, stay.intime, stay.outtime):
                stay.labs[itemid].append(point)


def add_emar(root, stays):
    emar_path = table_path(root, "emar")
    if not emar_path:
        return
    by_hadm = defaultdict(list)
    for stay in stays:
        by_hadm[stay.hadm_id].append(stay)
    pending = []
    wanted_ids = set()
    for row in iter_rows(emar_path):
        if not dose_was_given(row.get("event_txt")):
            continue
        when = parse_mimic_time(row.get("charttime"))
        hadm = as_id(row.get("hadm_id"))
        emar_id = (row.get("emar_id") or "").strip()
        medication = (row.get("medication") or "").strip()
        if when is None or not hadm or not emar_id or not medication:
            continue
        matched = [
            stay
            for stay in by_hadm.get(hadm, [])
            if in_window(when, stay.intime, stay.outtime)
        ]
        if not matched:
            continue
        pending.append((matched, emar_id, when, medication))
        wanted_ids.add(emar_id)

    details = defaultdict(list)
    detail_path = table_path(root, "emar_detail")
    if detail_path and wanted_ids:
        for row in iter_rows(detail_path):
            emar_id = (row.get("emar_id") or "").strip()
            if emar_id in wanted_ids:
                details[emar_id].append(row)

    for matched, emar_id, when, medication in pending:
        detail, dose = pick_detail(details.get(emar_id, []))
        if dose is None:
            continue
        route = med_route(detail.get("route") if detail else "")
        point = {"t": to_epoch_ms(when), "y": dose, "name": medication, "route": route}
        for stay in matched:
            stay.emar.append(point)


def add_prescriptions(root, stays):
    path = table_path(root, "prescriptions")
    if not path:
        return
    by_hadm = defaultdict(list)
    for stay in stays:
        by_hadm[stay.hadm_id].append(stay)
    for row in iter_rows(path):
        when = parse_mimic_time(row.get("starttime"))
        hadm = as_id(row.get("hadm_id"))
        drug = (row.get("drug") or "").strip()
        dose = parse_dose(row.get("dose_val_rx"))
        if when is None or not hadm or not drug or dose is None:
            continue
        point = {
            "t": to_epoch_ms(when),
            "y": dose,
            "name": drug,
            "route": med_route(row.get("route")),
        }
        for stay in by_hadm.get(hadm, []):
            if in_window(when, stay.intime, stay.outtime):
                stay.prescriptions.append(point)


def add_notes(root, stays):
    paths = [table_path(root, name) for name in NOTE_TABLES]
    by_hadm = defaultdict(list)
    for stay in stays:
        by_hadm[stay.hadm_id].append(stay)
    found = False
    for path in paths:
        if not path:
            continue
        found = True
        for row in iter_rows(path):
            note = note_from_row(row)
            if note is None or not note["hadm_id"]:
                continue
            for stay in by_hadm.get(note["hadm_id"], []):
                if in_window(note["when"], stay.intime, stay.select_max):
                    stay.note_rows.append(note)
    return found


def prepare_output(output_dir):
    if os.path.isfile(output_dir):
        raise MimicImportError("Output path %s is a file." % output_dir)
    os.makedirs(output_dir, exist_ok=True)
    cases_root = os.path.join(output_dir, "cases_all")
    if os.path.isdir(cases_root):
        shutil.rmtree(cases_root)
    os.makedirs(cases_root)
    stored = os.path.join(output_dir, "stored_results.txt")
    if not os.path.exists(stored):
        with open(stored, "w", encoding="utf-8") as handle:
            handle.write("")
    return cases_root


def import_mimic(mimic_dir, output_dir, user_id="mimicUser", stay_ids=None):
    """Write one study directory. Returns a summary and does not touch SQLite.

    ``stay_ids`` limits the folders. The default is every ``icustays`` row.
    The output directory name must contain ``_study``.
    """
    user_id = (user_id or "").strip()
    if not USER_ID_RE.fullmatch(user_id):
        raise MimicImportError("user_id must match [A-Za-z0-9_]+.")
    root = os.path.abspath(mimic_dir)
    if not os.path.isdir(root):
        raise MimicImportError("MIMIC directory %s was not found." % root)
    output_dir = os.path.abspath(output_dir)
    study_id = os.path.basename(output_dir)
    if "_study" not in study_id:
        raise MimicImportError("The output directory name must contain _study.")

    wanted = None
    if stay_ids is not None:
        wanted = set()
        for raw in stay_ids:
            stay_id = as_id(raw)
            if stay_id is None:
                raise MimicImportError("stay_id %r is not an integer id." % raw)
            wanted.add(stay_id)
        if not wanted:
            raise MimicImportError("No stay ids to import.")

    warnings = []
    stays = build_stays(root, wanted, warnings)
    items = index_by_id(load_rows(table_path(root, "d_items")), "itemid")
    labitems = index_by_id(load_rows(table_path(root, "d_labitems")), "itemid")
    omr_by_subject = load_omr(table_path(root, "omr"))

    add_chart_and_inputs(root, stays, items)
    add_labs(root, stays)
    add_emar(root, stays)
    add_prescriptions(root, stays)
    note_files = add_notes(root, stays)

    measures = []
    for stay in stays:
        measures.append(anthropometrics(stay, omr_by_subject.get(stay.subject_id, [])))
    include_measures = any(any(value is not None for value in triple) for triple in measures)

    cases_root = prepare_output(output_dir)
    variables = {}
    meds_catalog = {}
    case_details = {}
    for stay in stays:
        case_dir = os.path.join(cases_root, stay.stay_id)
        os.makedirs(case_dir)
        observations = build_observations(stay, items, labitems, variables)
        medications = build_medications(stay, items, meds_catalog)
        write_json(
            os.path.join(case_dir, "demographics.json"),
            demographics_for(stay, omr_by_subject, include_measures),
        )
        write_json(os.path.join(case_dir, "observations.json"), observations)
        write_json(os.path.join(case_dir, "medications.json"), medications)
        write_json(os.path.join(case_dir, "note_panel_data.json"), notes_object(stay.note_rows))
        case_details[stay.stay_id] = windows_for(stay)

    title_bar = ["id", "age", "sex", "race"]
    if include_measures:
        title_bar.extend(["height", "weight", "bmi"])
    write_json(
        os.path.join(output_dir, "data_layout.json"),
        {
            "title_bar": title_bar,
            "physio_panel_groups": list(PHYSIO_GROUPS),
            "med_panel_groups": list(MED_GROUPS),
            "lab_panel_groups": list(LAB_GROUPS),
            "note_panel_groups": list(NOTE_GROUPS),
        },
    )
    write_json(
        os.path.join(output_dir, "variable_details.json"),
        {key: variables[key] for key in sorted(variables, key=stay_sort_key)},
    )
    write_json(
        os.path.join(output_dir, "med_details.json"),
        {key: meds_catalog[key] for key in sorted(meds_catalog, key=stay_sort_key)},
    )
    write_json(os.path.join(output_dir, "case_details.json"), case_details)
    stay_ids_out = [stay.stay_id for stay in stays]
    write_json(
        os.path.join(output_dir, "user_details.json"),
        {
            user_id: {
                "last_accessed": None,
                "cases_assigned": stay_ids_out,
                "cases_completed": [],
            }
        },
    )
    return {
        "output_dir": output_dir,
        "study_id": study_id,
        "user_id": user_id,
        "stay_ids": stay_ids_out,
        "note_files": note_files,
        "warnings": warnings,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Write a Simple EMR study folder from a local MIMIC-IV extract."
    )
    parser.add_argument(
        "--mimic-dir",
        required=True,
        help="Local extract with hosp/, icu/, and optional note/ (.csv or .csv.gz).",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Study directory to write. The folder name must contain _study.",
    )
    parser.add_argument(
        "--user-id",
        default="mimicUser",
        help="Participant id assigned every imported stay. Default: mimicUser.",
    )
    parser.add_argument(
        "--stay-id",
        action="append",
        dest="stay_ids",
        help="Import only this stay_id. Repeat for several. Default: every stay.",
    )
    args = parser.parse_args(argv)
    try:
        summary = import_mimic(
            args.mimic_dir,
            args.output,
            user_id=args.user_id,
            stay_ids=args.stay_ids,
        )
    except MimicImportError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    for warning in summary["warnings"]:
        print("warning: %s" % warning, file=sys.stderr)
    print(
        "Wrote %s stays to %s" % (len(summary["stay_ids"]), summary["output_dir"])
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
