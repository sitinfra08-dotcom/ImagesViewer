#!/usr/bin/env python
from __future__ import annotations

import json, os, re, subprocess, sys, threading, tkinter as tk, urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any
import tkinter.font as tkfont

try:
    from PIL import Image, ImageTk, ImageDraw, ImageFont
except ImportError:
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "Pillow"])
        from PIL import Image, ImageTk, ImageDraw, ImageFont
    except Exception as e:
        messagebox.showerror("Pillow Error", f"ไม่สามารถติดตั้ง Pillow ได้\n\n{e}")
        raise SystemExit

# ── Constants ─────────────────────────────────────────────────────────────────
ROW_CHAINAGE_INTERVAL  = 5
PAVE_CHAINAGE_INTERVAL = 2
ROW_FRAME_OFFSET       = 0
PAVE_FRAME_OFFSET      = 2
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp")
DEVICE_CONFIGS   = {"TPL": "TPL", "LCMS": "LCMS", "XENOMATIX (future)": None}
APP_VERSION      = "2.1.2"
GITHUB_REPO      = "pawitrajantra21-droid/images-viewer"
GITHUB_API       = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

# ── Pavement table config ─────────────────────────────────────────────────────
# device -> metric -> (table_prefix, [columns])
PAVEMENT_CONFIG = {
    "TPL": {
        "IRI": ("Profiler_IRI",     ["SPEED", "LWP_IRI", "RWP_IRI", "LANE_IRI"]),
        "RUT": ("TPL_Processed",    ["RUT_EDG_SE", "RUT_CTR_SE", "RUT_SE"]),
        "MPD": ("Profiler_MPD",     ["LWP_MPD", "RWP_MPD", "LANE_MPD"]),
    },
    "LCMS": {
        "IRI": ("LCMS_Rough_Processed",   ["SPEED", "LWP_IRI", "RWP_IRI", "LANE_IRI"]),
        "RUT": ("LCMS_Rut_Processed",     ["LEFT_DEPTH", "RIGHT_DEPTH"]),   # Mean_RUT computed
        "MPD": ("LCMS_Texture_Processed", ["MPD_BAND_2", "MPD_BAND_4"]),   # Mean_MPD computed
    },
}
# สีของแต่ละ metric ใน info bar
METRIC_COLORS = {"IRI": "#FFD700", "RUT": "#FFFFFF", "MPD": "#00CC66"}

# ── Data classes ──────────────────────────────────────────────────────────────
@dataclass
class LinkRecord:
    run_name: str
    link_id: str
    chainage_start: float
    chainage_end: float

@dataclass
class ImageSlot:
    label: str
    camera: str
    run_name: str
    chainage: float
    frame: int
    path: Path | None

@dataclass
class PavementRow:
    chainage: float
    values: dict[str, float | None] = field(default_factory=dict)  # col -> value

# ── Helpers ───────────────────────────────────────────────────────────────────
def parse_number(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    if "+" in text:
        left, right = text.split("+", 1)
        try:
            return float(left) * 1000 + float(right)
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def natural_run_name(path: Path) -> str:
    m = re.search(r"(\d{8}_\d+)", path.name)
    return m.group(1) if m else path.stem


def is_survey_folder(path: Path) -> bool:
    if not path.is_dir():
        return False
    tpl  = (path / "Data").is_dir() and (path / "ROW").is_dir()  and (path / "PAVE").is_dir()
    lcms = (path / "Data").is_dir() and (path / "VIDEO").is_dir() and (path / "PHOTO").is_dir()
    return tpl or lcms


def find_survey_folders(base: Path) -> list[Path]:
    if not base.exists():
        return []
    results: set[Path] = set()
    pattern = re.compile(r"^survey_data_\d{8}$", re.IGNORECASE)
    try:
        for child in base.iterdir():
            try:
                if child.is_dir() and pattern.match(child.name) and is_survey_folder(child):
                    results.add(child)
            except PermissionError:
                continue
    except PermissionError:
        return []
    return sorted(results)


def chainage_to_frame(chainage: float, camera: str) -> int:
    if camera.upper() == "ROW":
        return max(1, int(round(chainage / ROW_CHAINAGE_INTERVAL)) + ROW_FRAME_OFFSET)
    return max(1, int(round(chainage / PAVE_CHAINAGE_INTERVAL)) + PAVE_FRAME_OFFSET)


def frame_to_chainage(frame: int, camera: str) -> float:
    """แปลง frame number กลับเป็น chainage
    ไม่หัก offset เพราะ frame จริงในชื่อไฟล์ไม่มี offset — offset ใช้แค่ตอนสร้าง initial slot"""
    camera = camera.upper()
    if camera in ("ROW", "VIDEO"):
        return frame * ROW_CHAINAGE_INTERVAL
    return frame * PAVE_CHAINAGE_INTERVAL


def frame_number_from_path(path: Path) -> int | None:
    """ดึงเลข frame จาก filename เช่น ...-00042.jpg → 42"""
    m = re.search(r"(\d+)$", path.stem)
    return int(m.group(1)) if m else None


def find_frame_image(root: Path, run_name: str, camera: str, frame: int) -> Path | None:
    camera = camera.upper()

    if camera == "PHOTO":
        photo_root = root / "PHOTO"
        if not photo_root.exists():
            return None
        frame_text = f"{frame:06d}"
        candidate_folders = [photo_root / f"Lcms_{run_name}", photo_root / run_name]
        try:
            for d in photo_root.iterdir():
                if d.is_dir() and d.name.endswith(run_name) and d not in candidate_folders:
                    candidate_folders.append(d)
        except PermissionError:
            pass
        for folder in candidate_folders:
            if not folder.exists():
                continue
            for stem_prefix in (f"Lcms_{run_name}", run_name):
                expected = folder / f"{stem_prefix}_{frame_text}.jpg"
                if expected.exists():
                    return expected
            for p in folder.glob("*.jpg"):
                if p.stem.endswith(frame_text):
                    return p
        return None

    if camera == "VIDEO":
        run_dir = root / "VIDEO" / run_name
        if not run_dir.exists():
            return None
        frame_text = f"{frame:05d}"
        expected = run_dir / "ROW-0" / f"{run_name}-ROW-0-{frame_text}.jpg"
        if expected.exists():
            return expected
        for p in run_dir.rglob("*.jpg"):
            if p.stem.endswith(frame_text):
                return p
        return None

    run_dir = root / camera / run_name
    if not run_dir.exists():
        return None
    frame_text = f"{frame:05d}"
    expected = run_dir / f"{camera}-0" / f"{run_name}-{camera}-0-{frame_text}.jpg"
    if expected.exists():
        return expected
    pattern = re.compile(rf"{re.escape(camera)}-\d+-0*{frame}$", re.IGNORECASE)
    for p in run_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and pattern.search(p.stem):
            return p
    return None


def get_pyodbc():
    try:
        import pyodbc; return pyodbc  # type: ignore
    except ImportError:
        if not messagebox.askyesno("ติดตั้ง pyodbc",
                                   "ยังไม่มี pyodbc\n\nต้องการติดตั้งตอนนี้ด้วยคำสั่ง pip install pyodbc ไหม?"):
            return None
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install", "pyodbc"])
            import pyodbc; return pyodbc  # type: ignore
        except Exception as exc:
            messagebox.showerror("ติดตั้ง pyodbc", f"ติดตั้ง pyodbc ไม่สำเร็จ:\n{exc}")
            return None


def find_column(columns: list[str], candidates: list[str]) -> str | None:
    normalized = {normalize_name(c): c for c in columns}
    for candidate in candidates:
        found = normalized.get(normalize_name(candidate))
        if found:
            return found
    return None


def pick_keycode_table(tables: list[str], run_name: str) -> str | None:
    run_key = normalize_name(run_name)
    kc = [t for t in tables if normalize_name(t).startswith("keycoderaw")]
    return next((t for t in kc if run_key in normalize_name(t)), kc[0] if kc else None)


def read_keycode_links(root: Path) -> tuple[list[LinkRecord], str | None]:
    pyodbc = get_pyodbc()
    if pyodbc is None:
        return [], "ยังไม่มี pyodbc จึงยังอ่าน .mdb ไม่ได้"
    drivers = [d for d in pyodbc.drivers() if "Access" in d and ("*.mdb" in d or "*.accdb" in d)]
    if not drivers:
        return [], "ไม่พบ Microsoft Access ODBC driver สำหรับอ่าน .mdb"
    data_dir = root / "Data"
    if not data_dir.exists():
        return [], "ไม่พบโฟลเดอร์ Data"
    links, errors = [], []
    for mdb_path in sorted(data_dir.glob("*.mdb")):
        run_name = natural_run_name(mdb_path)
        try:
            conn   = pyodbc.connect(f"DRIVER={{{drivers[-1]}}};DBQ={mdb_path};", timeout=5)
            cursor = conn.cursor()
            tables = [str(r.table_name) for r in cursor.tables(tableType="TABLE")
                      if r.table_name and not str(r.table_name).startswith("MSys")]
            table  = pick_keycode_table(tables, run_name)
            if not table:
                errors.append(f"{mdb_path.name}: ไม่พบตาราง KeyCode_Raw"); continue
            cursor.execute(f"SELECT * FROM [{table}]")
            columns   = [d[0] for d in cursor.description]
            link_col  = find_column(columns, ["link_id", "linkid", "link"])
            start_col = find_column(columns, ["chainage_start", "chainagestart", "chaina", "event_str", "event_start"])
            end_col   = find_column(columns, ["chainage_end", "chainageend", "chai", "event_end"])
            if not start_col or not end_col:
                errors.append(f"{mdb_path.name}: ไม่พบ Chainage_Start/End ใน {table}"); continue
            for row in cursor.fetchall():
                d     = dict(zip(columns, row))
                start = parse_number(d.get(start_col))
                end   = parse_number(d.get(end_col))
                if start is None or end is None:
                    continue
                link_id = str(d.get(link_col) if link_col else "").strip() or "(no link_id)"
                links.append(LinkRecord(run_name, link_id, start, end))
        except Exception as exc:
            errors.append(f"{mdb_path.name}: {exc}")
    return links, "\n".join(errors[:5]) if errors else None


# ── Pavement data reader ──────────────────────────────────────────────────────
def read_pavement_data(
    root: Path,
    run_name: str,
    device: str,
    chainage: float,
) -> dict[str, dict[str, float | None]]:
    """
    Returns: { "IRI": {"LWP_IRI": 1.23, ...}, "RUT": {...}, "MPD": {...} }
    หา row ที่ CHAINAGE ใกล้ที่สุดใน ±tolerance
    """
    result: dict[str, dict[str, float | None]] = {}
    pyodbc = get_pyodbc()
    if pyodbc is None:
        return result
    drivers = [d for d in pyodbc.drivers() if "Access" in d and ("*.mdb" in d or "*.accdb" in d)]
    if not drivers:
        return result
    data_dir = root / "Data"
    if not data_dir.exists():
        return result

    # หา .mdb ของ run นี้
    mdb_path = None
    for p in sorted(data_dir.glob("*.mdb")):
        if natural_run_name(p) == run_name:
            mdb_path = p
            break
    if not mdb_path:
        return result

    config = PAVEMENT_CONFIG.get(device, {})
    try:
        conn   = pyodbc.connect(f"DRIVER={{{drivers[-1]}}};DBQ={mdb_path};", timeout=5)
        cursor = conn.cursor()
        all_tables = [str(r.table_name) for r in cursor.tables(tableType="TABLE")
                      if r.table_name and not str(r.table_name).startswith("MSys")]
        norm_tables = {normalize_name(t): t for t in all_tables}

        for metric, (prefix, want_cols) in config.items():
            # หาตารางที่ขึ้นต้นด้วย prefix (case-insensitive)
            norm_prefix = normalize_name(prefix)
            table_real = next(
                (norm_tables[k] for k in norm_tables if k.startswith(norm_prefix)),
                None
            )
            if not table_real:
                result[metric] = {c: None for c in want_cols}
                continue
            try:
                cursor.execute(f"SELECT * FROM [{table_real}]")
                cols = [d[0] for d in cursor.description]
                ch_col = find_column(cols, ["chainage", "chaina", "dist", "distance"])
                if not ch_col:
                    result[metric] = {c: None for c in want_cols}
                    continue
                best_row = None
                best_diff = float("inf")
                for row in cursor.fetchall():
                    d = dict(zip(cols, row))
                    ch = parse_number(d.get(ch_col))
                    if ch is None:
                        continue
                    diff = abs(ch - chainage)
                    if diff < best_diff:
                        best_diff = diff
                        best_row = d
                metric_vals: dict[str, float | None] = {}
                for wc in want_cols:
                    real_col = find_column(cols, [wc])
                    if best_row and real_col:
                        metric_vals[wc] = parse_number(best_row.get(real_col))
                    else:
                        metric_vals[wc] = None
                result[metric] = metric_vals
            except Exception:
                result[metric] = {c: None for c in want_cols}
    except Exception:
        pass

    # คำนวณ computed columns สำหรับ LCMS
    if device == "LCMS":
        if "RUT" in result:
            ld = result["RUT"].get("LEFT_DEPTH")
            rd = result["RUT"].get("RIGHT_DEPTH")
            result["RUT"]["Mean_RUT"] = (ld + rd) / 2 if ld is not None and rd is not None else None
        if "MPD" in result:
            b2 = result["MPD"].get("MPD_BAND_2")
            b4 = result["MPD"].get("MPD_BAND_4")
            result["MPD"]["Mean_MPD"] = (b2 + b4) / 2 if b2 is not None and b4 is not None else None

    return result


def read_pavement_series(
    root: Path, run_name: str, device: str
) -> dict[str, list[tuple[float, float]]]:
    """
    อ่านข้อมูลทั้งหมดของ run สำหรับกราฟ
    Returns: { "IRI": [(chainage, LANE_IRI), ...], "RUT": [...], "MPD": [...] }
    """
    series: dict[str, list[tuple[float, float]]] = {"IRI": [], "RUT": [], "MPD": []}
    summary_col = {
        "TPL":  {"IRI": "LANE_IRI", "RUT": "RUT_SE",   "MPD": "LANE_MPD"},
        "LCMS": {"IRI": "LANE_IRI", "RUT": "Mean_RUT",  "MPD": "Mean_MPD"},
    }
    pyodbc = get_pyodbc()
    if pyodbc is None:
        return series
    drivers = [d for d in pyodbc.drivers() if "Access" in d and ("*.mdb" in d or "*.accdb" in d)]
    if not drivers:
        return series
    data_dir = root / "Data"
    if not data_dir.exists():
        return series
    mdb_path = next((p for p in sorted(data_dir.glob("*.mdb")) if natural_run_name(p) == run_name), None)
    if not mdb_path:
        return series
    config = PAVEMENT_CONFIG.get(device, {})
    scols  = summary_col.get(device, {})
    try:
        conn        = pyodbc.connect(f"DRIVER={{{drivers[-1]}}};DBQ={mdb_path};", timeout=5)
        cursor      = conn.cursor()
        all_tables  = [str(r.table_name) for r in cursor.tables(tableType="TABLE")
                       if r.table_name and not str(r.table_name).startswith("MSys")]
        norm_tables = {normalize_name(t): t for t in all_tables}
        for metric, (prefix, want_cols) in config.items():
            sum_col    = scols.get(metric)
            if not sum_col:
                continue
            norm_prefix = normalize_name(prefix)
            table_real  = next((norm_tables[k] for k in norm_tables if k.startswith(norm_prefix)), None)
            if not table_real:
                continue
            try:
                cursor.execute(f"SELECT * FROM [{table_real}]")
                cols   = [d[0] for d in cursor.description]
                ch_col = find_column(cols, ["chainage", "chaina", "dist", "distance"])
                # สำหรับ LCMS RUT/MPD ต้องคำนวณ mean เอง
                if device == "LCMS" and metric == "RUT":
                    l_col = find_column(cols, ["LEFT_DEPTH"])
                    r_col = find_column(cols, ["RIGHT_DEPTH"])
                    for row in cursor.fetchall():
                        d  = dict(zip(cols, row))
                        ch = parse_number(d.get(ch_col)) if ch_col else None
                        lv = parse_number(d.get(l_col)) if l_col else None
                        rv = parse_number(d.get(r_col)) if r_col else None
                        if ch is not None and lv is not None and rv is not None:
                            series[metric].append((ch, (lv + rv) / 2))
                elif device == "LCMS" and metric == "MPD":
                    b2_col = find_column(cols, ["MPD_BAND_2"])
                    b4_col = find_column(cols, ["MPD_BAND_4"])
                    for row in cursor.fetchall():
                        d  = dict(zip(cols, row))
                        ch = parse_number(d.get(ch_col)) if ch_col else None
                        b2 = parse_number(d.get(b2_col)) if b2_col else None
                        b4 = parse_number(d.get(b4_col)) if b4_col else None
                        if ch is not None and b2 is not None and b4 is not None:
                            series[metric].append((ch, (b2 + b4) / 2))
                else:
                    val_col = find_column(cols, [sum_col] + want_cols)
                    for row in cursor.fetchall():
                        d  = dict(zip(cols, row))
                        ch = parse_number(d.get(ch_col)) if ch_col else None
                        v  = parse_number(d.get(val_col)) if val_col else None
                        if ch is not None and v is not None:
                            series[metric].append((ch, v))
                series[metric].sort(key=lambda x: x[0])
            except Exception:
                pass
    except Exception:
        pass
    return series
def draw_info_bar(
    img: Image.Image,
    pave_data: dict[str, dict[str, float | None]],
    bar_height: int = 56,
) -> Image.Image:
    """ไม่วาดลงภาพอีกต่อไป — ค่า IRI/RUT/MPD แสดงใน tk.Label ใต้หน้าต่างแทน"""
    return img


# คอลัมน์ที่ต้องแสดงเป็นตัวหนา แยกตาม device
BOLD_COLS = {
    "TPL":  {"LANE_IRI", "RUT_SE", "LANE_MPD"},
    "LCMS": {"LANE_IRI", "Mean_RUT", "Mean_MPD"},
}

# ชื่อ unit ที่แสดงหลัง metric
METRIC_UNIT = {"IRI": "IRI (m/km)", "RUT": "RUT (mm)", "MPD": "MPD (mm)"}
BG = "#000000"

def build_pave_bar(
    parent: tk.Widget,
    pave_data: dict[str, dict[str, float | None]],
    device: str
) -> tk.Frame:

    bar = tk.Frame(parent, bg=BG)

    gf = tk.Frame(bar, bg=BG)
    gf.pack(fill="x", padx=8, pady=4)

    # Col0 = Metric
    gf.columnconfigure(0, minsize=140)

    # Col1-4 = Data
    for c in range(1, 5):
        gf.columnconfigure(
            c,
            weight=1,
            uniform="pavecol",
            minsize=120
        )

    row = 0

    for metric in ("IRI", "RUT", "MPD"):

        data = pave_data.get(metric, {})
        color = METRIC_COLORS.get(metric, "#FFFFFF")

        tk.Label(
            gf,
            text=METRIC_UNIT.get(metric, metric),
            bg=BG,
            fg=color,
            font=("Consolas", 10, "bold"),
            anchor="w"
        ).grid(
            row=row,
            column=0,
            rowspan=2,
            sticky="w",
            padx=(0, 8)
        )

        items = list(data.items())

        # IRI เริ่ม Col1
        # RUT/MPD เริ่ม Col2 เพื่อเว้นช่อง SPEED
        start_col = 1 if metric == "IRI" else 2

        for idx, (name, value) in enumerate(items):

            col = start_col + idx

            if col > 4:
                break

            is_main = (
                (metric == "IRI" and idx == len(items) - 1) or
                (metric == "RUT" and idx == len(items) - 1) or
                (metric == "MPD" and idx == len(items) - 1)
            )

            tk.Label(
                gf,
                text=name,
                bg=BG,
                fg=color,
                font=("Consolas", 10,
                      "bold" if is_main else "normal")
            ).grid(
                row=row,
                column=col,
                sticky="ew",
                padx=2
            )

            tk.Label(
                gf,
                text="-" if value is None else f"{value:.2f}",
                bg=BG,
                fg=color if is_main else "#FFFFFF",
                font=("Consolas", 10,
                      "bold" if is_main else "normal")
            ).grid(
                row=row + 1,
                column=col,
                sticky="ew",
                padx=2,
                pady=(0, 2)
            )

        row += 2

        if metric != "MPD":

            tk.Frame(
                gf,
                bg="#333333",
                height=1
            ).grid(
                row=row,
                column=0,
                columnspan=5,
                sticky="ew",
                pady=1
            )

            row += 1

    return bar


# ── Auto-update ───────────────────────────────────────────────────────────────
VERSION_RE = re.compile(r"[Vv]?\.?(\d+)\.(\d+)\.(\d+)")

def version_tuple(v: str) -> tuple[int, ...]:
    """รองรับ '2.1.2', 'v2.1.2', 'V.2.1.2' ทุกรูปแบบ"""
    m = VERSION_RE.search(str(v))
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    parts = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def check_for_update(current_version: str, parent: tk.Tk) -> None:
    try:
        app_dir = Path(__file__).resolve().parent
        config_path = app_dir / "config.json"
        if config_path.exists():
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if not cfg.get("check_updates", True):
                return

        # อ่านเวอร์ชัน local ล่าสุดจากไฟล์ ImagesViewer_V.x.x.x.py ในโฟลเดอร์
        local_ver = version_tuple(current_version)
        file_re = re.compile(r"^ImagesViewer_V\.(\d+)\.(\d+)\.(\d+)\.py$", re.IGNORECASE)
        for p in sorted(app_dir.glob("ImagesViewer_V.*.py")):
            m = file_re.match(p.name)
            if m:
                v = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if v > local_ver:
                    local_ver = v

        # ดึง releases ทั้งหมดจาก GitHub เพื่อหา tag V.x.x.x ที่ใหม่สุด
        api_list = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
        req = urllib.request.Request(api_list, headers={"User-Agent": "ImagesViewer"})
        with urllib.request.urlopen(req, timeout=6) as r:
            releases = json.loads(r.read())

        tag_re = re.compile(r"^[Vv]\.(\d+)\.(\d+)\.(\d+)$")
        best_ver: tuple[int, ...] | None = None
        best_release: dict | None = None
        for rel in releases:
            tag = str(rel.get("tag_name", ""))
            m = tag_re.match(tag.strip())
            if m:
                v = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if best_ver is None or v > best_ver:
                    best_ver = v
                    best_release = rel

        if best_ver is None or best_release is None:
            return
        if best_ver <= local_ver:
            return

        # หา asset .py ก่อน ถ้าไม่มีใช้ .zip
        assets = best_release.get("assets", [])
        asset = next((a for a in assets if a["name"].lower().endswith(".py")), None)
        if not asset:
            asset = next((a for a in assets if a["name"].lower().endswith(".zip")), None)
        if not asset:
            return

        latest_str = f"{best_ver[0]}.{best_ver[1]}.{best_ver[2]}"
        asset_url  = asset["browser_download_url"]
        asset_name = asset["name"]
        parent.after(0, lambda: prompt_update(latest_str, local_ver, asset_url, asset_name, parent))
    except Exception:
        pass


def prompt_update(latest: str, current: tuple, url: str, asset_name: str, parent: tk.Tk) -> None:
    cur_str = f"{current[0]}.{current[1]}.{current[2]}"
    if not messagebox.askyesno(
        "มีเวอร์ชันใหม่",
        f"พบเวอร์ชันใหม่ V.{latest}\n"
        f"เวอร์ชันปัจจุบัน V.{cur_str}\n\n"
        "ต้องการดาวน์โหลดและอัปเดตตอนนี้เลยไหม?\n"
        "(ไฟล์เดิมจะไม่ถูกทับ)"
    ):
        return
    try:
        import tempfile, zipfile as zf, shutil
        app_dir = Path(__file__).resolve().parent
        new_filename = f"ImagesViewer_V.{latest}.py"
        new_path = app_dir / new_filename

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / asset_name
            urllib.request.urlretrieve(url, tmp_path)
            if asset_name.lower().endswith(".zip"):
                with zf.ZipFile(tmp_path) as z:
                    py_files = [n for n in z.namelist() if n.endswith(".py")]
                    if not py_files:
                        messagebox.showerror("ข้อผิดพลาด", "ไม่พบไฟล์ .py ใน zip")
                        return
                    z.extract(py_files[0], tmp)
                    shutil.copy2(Path(tmp) / py_files[0], new_path)
            else:
                shutil.copy2(tmp_path, new_path)

        messagebox.showinfo(
            "อัปเดตสำเร็จ",
            f"บันทึกไฟล์ใหม่: {new_filename}\n\nกรุณาเปิดโปรแกรมใหม่ผ่าน launcher.bat"
        )
    except Exception as e:
        messagebox.showerror("ข้อผิดพลาด", f"ดาวน์โหลดไม่สำเร็จ:\n{e}")


# ── Pavement chart window ─────────────────────────────────────────────────────
class PaveChartWindow(tk.Toplevel):
    """กราฟเส้น IRI / RUT / MPD vs Chainage พร้อมเส้นประแนวตั้งเลื่อนได้"""

    COLORS = {"IRI": "#FFD700", "RUT": "#FFFFFF", "MPD": "#00CC66"}
    PAD    = {"left": 70, "right": 20, "top": 30, "bottom": 50}

    def __init__(self, parent, run_name: str,
                 series: dict[str, list[tuple[float, float]]],
                 initial_chainage: float = 0.0):
        super().__init__(parent)
        self.title(f"กราฟ IRI / RUT / MPD — {run_name}")
        self.geometry("900x520")
        self.series   = series
        self.ch_mark  = initial_chainage
        self._drag    = False
        first_metric = next((m for m in ("IRI", "RUT", "MPD") if self.series.get(m)), "IRI")
        self.metric_var = tk.StringVar(value=first_metric)

        # ── toolbar ──────────────────────────────────────────────────────────
        tb = ttk.Frame(self)
        tb.pack(fill="x", padx=8, pady=4)
        ttk.Label(tb, text=f"Run: {run_name}").pack(side="left")
        ttk.Label(tb, text="Graph").pack(side="left", padx=(16, 4))
        self.metric_combo = ttk.Combobox(
            tb,
            textvariable=self.metric_var,
            values=[m for m in ("IRI", "RUT", "MPD") if self.series.get(m)] or ["IRI", "RUT", "MPD"],
            width=8,
            state="readonly",
        )
        self.metric_combo.pack(side="left")
        self.metric_combo.bind("<<ComboboxSelected>>", lambda _e: self._draw())
        self.ch_var = tk.StringVar(value=f"Chainage: {initial_chainage:g}")
        ttk.Label(tb, textvariable=self.ch_var).pack(side="right")

        # ── canvas ────────────────────────────────────────────────────────────
        self.canvas = tk.Canvas(self, bg="#1a1a1a", cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>",    lambda _e: self._draw())
        self.canvas.bind("<ButtonPress-1>",   self._on_click)
        self.canvas.bind("<B1-Motion>",       self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", False))

        # legend
        leg = tk.Frame(self, bg="#1a1a1a")
        leg.pack(fill="x", padx=8, pady=(0, 4))
        for metric, color in self.COLORS.items():
            tk.Label(leg, text=f"── {metric}", fg=color, bg="#1a1a1a",
                     font=("Consolas", 10)).pack(side="left", padx=10)

        self.after(100, self._draw)

    # ── coordinate helpers ────────────────────────────────────────────────────
    def _all_ch(self):
        pts = [ch for pts in self.series.values() for ch, _ in pts]
        return (min(pts), max(pts)) if pts else (0, 1)

    def _all_vals(self, metric):
        pts = self.series.get(metric, [])
        return [v for _, v in pts] if pts else []

    def _ch_to_x(self, ch, ch_min, ch_max, w):
        p = self.PAD
        plot_w = w - p["left"] - p["right"]
        if ch_max == ch_min:
            return p["left"]
        return p["left"] + (ch - ch_min) / (ch_max - ch_min) * plot_w

    def _val_to_y(self, v, v_min, v_max, h, metric_idx, n_metrics):
        p = self.PAD
        plot_h  = (h - p["top"] - p["bottom"]) / n_metrics
        y_top   = p["top"] + metric_idx * plot_h
        if v_max == v_min:
            return y_top + plot_h / 2
        return y_top + (1 - (v - v_min) / (v_max - v_min)) * (plot_h * 0.85)

    def _x_to_ch(self, x, ch_min, ch_max, w):
        p = self.PAD
        plot_w = w - p["left"] - p["right"]
        if plot_w <= 0:
            return ch_min
        ratio = (x - p["left"]) / plot_w
        return ch_min + ratio * (ch_max - ch_min)

    # ── draw ──────────────────────────────────────────────────────────────────
    def _draw(self):
        c  = self.canvas
        c.delete("all")
        w  = c.winfo_width()
        h  = c.winfo_height()
        if w < 10 or h < 10:
            return
        p        = self.PAD
        ch_min, ch_max = self._all_ch()
        selected = self.metric_var.get()
        metrics  = [selected] if self.series.get(selected) else [m for m in ["IRI", "RUT", "MPD"] if self.series.get(m)]
        n        = len(metrics) or 1

        # พื้นหลัง subplot แต่ละ metric
        plot_h_each = (h - p["top"] - p["bottom"]) / n
        for i, metric in enumerate(metrics):
            y_top = p["top"] + i * plot_h_each
            y_bot = y_top + plot_h_each * 0.92
            color = self.COLORS[metric]
            # กรอบ
            c.create_rectangle(p["left"], y_top, w - p["right"], y_bot,
                                outline="#333333", fill="#111111")
            # ชื่อ metric
            c.create_text(p["left"] - 5, (y_top + y_bot) / 2,
                          text=metric, fill=color, font=("Consolas", 9, "bold"),
                          anchor="e")
            vals = self._all_vals(metric)
            if not vals:
                continue
            v_min, v_max = min(vals), max(vals)
            margin = (v_max - v_min) * 0.1 or 0.1
            v_min -= margin
            v_max += margin

            # grid Y
            for tick in range(5):
                tv = v_min + tick * (v_max - v_min) / 4
                ty = self._val_to_y(tv, v_min, v_max, h, i, n)
                if y_top <= ty <= y_bot:
                    c.create_line(p["left"], ty, w - p["right"], ty,
                                  fill="#2a2a2a", dash=(3, 5))
                    c.create_text(p["left"] - 4, ty, text=f"{tv:.1f}",
                                  fill="#888888", font=("Consolas", 8), anchor="e")

            # เส้นกราฟ
            pts_xy = []
            for ch, v in self.series[metric]:
                x  = self._ch_to_x(ch, ch_min, ch_max, w)
                yy = self._val_to_y(v, v_min, v_max, h, i, n)
                if y_top <= yy <= y_bot:
                    pts_xy.append((x, yy))
            if len(pts_xy) >= 2:
                flat = [coord for xy in pts_xy for coord in xy]
                c.create_line(*flat, fill=color, width=1.5, smooth=True)

        # แกน X — chainage ticks
        y_axis = h - p["bottom"] + 4
        n_ticks = 8
        for i in range(n_ticks + 1):
            ch = ch_min + i * (ch_max - ch_min) / n_ticks
            x  = self._ch_to_x(ch, ch_min, ch_max, w)
            c.create_text(x, y_axis + 6, text=f"{ch:.0f}",
                          fill="#888888", font=("Consolas", 8), anchor="n")
        c.create_text(w // 2, h - 10, text="Chainage (m)",
                      fill="#888888", font=("Consolas", 9))

        # เส้นประแนวตั้ง (chainage marker)
        x_mark = self._ch_to_x(self.ch_mark, ch_min, ch_max, w)
        c.create_line(x_mark, p["top"], x_mark, h - p["bottom"],
                      fill="#FF4444", width=1.5, dash=(6, 4), tags="marker")
        c.create_text(x_mark, p["top"] - 10, text=f"{self.ch_mark:.0f}",
                      fill="#FF4444", font=("Consolas", 9, "bold"), tags="marker")

    def _on_click(self, event):
        self._drag = True
        self._move_marker(event.x)

    def _on_drag(self, event):
        if self._drag:
            self._move_marker(event.x)

    def _move_marker(self, x):
        w      = self.canvas.winfo_width()
        ch_min, ch_max = self._all_ch()
        self.ch_mark = max(ch_min, min(ch_max, self._x_to_ch(x, ch_min, ch_max, w)))
        self.ch_var.set(f"Chainage: {self.ch_mark:.0f}")
        self._draw()


# ── Embedded chart (ฝังใน Frame แทน Toplevel) ────────────────────────────────
class EmbeddedChart(tk.Frame):
    """Embedded pavement chart with a metric dropdown and full run range."""

    COLORS = {"IRI": "#FFD700", "RUT": "#FFFFFF", "MPD": "#00CC66"}
    PAD = {"left": 60, "right": 16, "top": 22, "bottom": 36}

    def __init__(self, parent, series: dict, initial_chainage: float = 0.0):
        super().__init__(parent, bg="#1a1a1a")
        self.series = series
        self.ch_mark = initial_chainage
        first_metric = next((m for m in ("IRI", "RUT", "MPD") if self.series.get(m)), "IRI")
        self.metric_var = tk.StringVar(value=first_metric)

        hdr = tk.Frame(self, bg="#1a1a1a")
        hdr.pack(fill="x", padx=6)
        tk.Label(hdr, text="Graph", fg="#DDDDDD", bg="#1a1a1a",
                 font=("Consolas", 9, "bold")).pack(side="left", padx=(8, 4))
        self.metric_combo = ttk.Combobox(
            hdr,
            textvariable=self.metric_var,
            values=[m for m in ("IRI", "RUT", "MPD") if self.series.get(m)] or ["IRI", "RUT", "MPD"],
            width=8,
            state="readonly",
        )
        self.metric_combo.pack(side="left")
        self.metric_combo.bind("<<ComboboxSelected>>", lambda _e: self._draw())
        self.ch_lbl = tk.Label(hdr, text=f"Chainage: {initial_chainage:g}",
                               fg="#FF4444", bg="#1a1a1a", font=("Consolas", 10, "bold"))
        self.ch_lbl.pack(side="right", padx=8)

        self.canvas = tk.Canvas(self, bg="#1a1a1a", height=180)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw())

    def update_chainage(self, ch: float):
        self.ch_mark = ch
        self.ch_lbl.config(text=f"Chainage: {ch:g}")
        self._draw()

    def _window(self):
        pts = [ch for metric_pts in self.series.values() for ch, _ in metric_pts]
        return (min(pts), max(pts)) if pts else (0, 1)

    def _ch_to_x(self, ch, ch_min, ch_max, w):
        p = self.PAD
        pw = w - p["left"] - p["right"]
        if ch_max == ch_min:
            return p["left"] + pw / 2
        return p["left"] + (ch - ch_min) / (ch_max - ch_min) * pw

    def _draw(self):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 20 or h < 20:
            return
        p = self.PAD
        ch_min, ch_max = self._window()
        metric = self.metric_var.get()
        metrics = [metric] if self.series.get(metric) else [m for m in ("IRI", "RUT", "MPD") if self.series.get(m)]
        n = len(metrics) or 1
        plot_h_each = (h - p["top"] - p["bottom"]) / n

        for i, metric in enumerate(metrics):
            y_top = p["top"] + i * plot_h_each
            y_bot = y_top + plot_h_each * 0.90
            color = self.COLORS.get(metric, "#FFFFFF")
            c.create_rectangle(p["left"], y_top, w - p["right"], y_bot,
                               outline="#333333", fill="#111111")
            c.create_text(p["left"] - 4, (y_top + y_bot) / 2,
                          text=metric, fill=color, font=("Consolas", 8, "bold"), anchor="e")

            pts_in = list(self.series.get(metric, []))
            if not pts_in:
                continue
            vals = [v for _, v in pts_in]
            v_min, v_max = min(vals), max(vals)
            margin = (v_max - v_min) * 0.1 or 0.1
            v_min -= margin
            v_max += margin

            def to_y(v, vm=v_min, vx=v_max, yt=y_top, yb=y_bot):
                return yt + (1 - (v - vm) / (vx - vm)) * (yb - yt) * 0.85 if vx != vm else (yt + yb) / 2

            for tick in range(4):
                tv = v_min + tick * (v_max - v_min) / 3
                ty = to_y(tv)
                if y_top <= ty <= y_bot:
                    c.create_line(p["left"], ty, w - p["right"], ty, fill="#2a2a2a", dash=(2, 4))
                    c.create_text(p["left"] - 3, ty, text=f"{tv:.1f}",
                                  fill="#666666", font=("Consolas", 7), anchor="e")

            pts_xy = []
            for ch, v in pts_in:
                x = self._ch_to_x(ch, ch_min, ch_max, w)
                yy = to_y(v)
                if y_top <= yy <= y_bot:
                    pts_xy.append((x, yy))
            if len(pts_xy) >= 2:
                flat = [coord for xy in pts_xy for coord in xy]
                c.create_line(*flat, fill=color, width=1.5, smooth=True)
            elif len(pts_xy) == 1:
                x, yy = pts_xy[0]
                c.create_oval(x - 2, yy - 2, x + 2, yy + 2, fill=color, outline=color)

        y_ax = h - p["bottom"] + 2
        for ch_tick in [ch_min + i * (ch_max - ch_min) / 4 for i in range(5)]:
            x = self._ch_to_x(ch_tick, ch_min, ch_max, w)
            c.create_text(x, y_ax + 4, text=f"{ch_tick:.0f}",
                          fill="#666666", font=("Consolas", 7), anchor="n")

        marker_ch = max(ch_min, min(ch_max, self.ch_mark))
        x_mid = self._ch_to_x(marker_ch, ch_min, ch_max, w)
        c.create_line(x_mid, p["top"], x_mid, h - p["bottom"],
                      fill="#FF4444", width=2, dash=(6, 3))
        c.create_text(x_mid, h - p["bottom"] + 14, text=f"{marker_ch:.0f}",
                      fill="#FF4444", font=("Consolas", 7, "bold"), anchor="n")


# ── Widgets ───────────────────────────────────────────────────────────────────
class ScrollFrame(ttk.Frame):
    def __init__(self, parent: tk.Widget):
        super().__init__(parent)
        self.canvas    = tk.Canvas(self, borderwidth=0, highlightthickness=0)
        self.inner     = ttk.Frame(self.canvas)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>",  lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda  e: self.canvas.itemconfigure(self.window_id, width=e.width))


class MultiImageViewer(tk.Toplevel):
    """เปิดภาพหลาย slot พร้อมกัน เลื่อน frame ซิงค์กัน + pave bar ใต้ภาพ"""

    def __init__(self, parent, slot_groups: list[tuple[str, list[Path], dict]],
                 initial_indices: list[int],
                 root_dir: "Path | None" = None,
                 run_name: str = "",
                 device: str = ""):
        super().__init__(parent)
        self.title("Image Viewer")
        self.geometry("1280x860")
        self.slot_groups  = slot_groups
        self.indices      = list(initial_indices)
        self.zoom         = 1.0
        self.photos: list = []
        self.root_dir     = root_dir
        self.run_name     = run_name
        self.device       = device
        self._pave_bar: "tk.Frame | None" = None
        self._redraw_after_id: "str | None" = None
        self._pan: list[list[int]] = []   # [pan_x, pan_y] ต่อ canvas
        self._drag_start: "tuple[int,int,int] | None" = None
        self.title_vars: list[tk.StringVar] = []

        # toolbar
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=4)
        ttk.Button(toolbar, text="\u25c4 previous", command=self.previous_frame).pack(side="left", padx=6)
        ttk.Button(toolbar, text="Next \u25ba",    command=self.next_frame   ).pack(side="left", padx=6)
        ttk.Button(toolbar, text="Zoom +",            command=self.zoom_in      ).pack(side="left", padx=4)
        ttk.Button(toolbar, text="Zoom -",            command=self.zoom_out     ).pack(side="left", padx=4)

        # bottom area — pave bar + embedded chart
        self.show_pave  = False
        self._chart: "EmbeddedChart | None" = None
        self._series: dict = {}

        bottom_area = tk.Frame(self)
        bottom_area.pack(side="bottom", fill="x")

        self.btn_pave = ttk.Button(
            bottom_area,
            text="📊 ดูข้อมูล/กราฟ",
            command=self.toggle_pave
        )
        self.btn_pave.pack(pady=4)

        self._pave_bar_holder = tk.Frame(
            bottom_area,
            bg="#000000",
            highlightbackground="#444444",
            highlightthickness=1
        )
        self._chart_holder = tk.Frame(
            bottom_area,
            bg="#1a1a1a",
            highlightbackground="#444444",
            highlightthickness=1
        )

        # canvas grid
        grid_frame = ttk.Frame(self)
        grid_frame.pack(fill="both", expand=True)
        n_cols = max(len(slot_groups), 1)
        for c in range(n_cols):
            grid_frame.columnconfigure(c, weight=1)
        grid_frame.rowconfigure(0, weight=1)

        self.canvases: list[tk.Canvas] = []
        for col, (label, _, _pd) in enumerate(slot_groups):
            frm = ttk.LabelFrame(grid_frame, text=label, padding=4)
            frm.grid(row=0, column=col, sticky="nsew", padx=4, pady=4)
            frm.rowconfigure(1, weight=1)
            frm.columnconfigure(0, weight=1)
            title_var = tk.StringVar(value="")
            ttk.Label(frm, textvariable=title_var, anchor="center").grid(row=0, column=0, sticky="ew", pady=(0, 4))
            self.title_vars.append(title_var)
            c = tk.Canvas(frm, bg="black", cursor="fleur")
            c.grid(row=1, column=0, sticky="nsew")
            c.bind("<Configure>", self._on_resize)
            c.bind("<ButtonPress-1>",   lambda e, col=col: self._drag_start_cb(e, col))
            c.bind("<B1-Motion>",       lambda e, col=col: self._drag_move_cb(e, col))
            c.bind("<ButtonRelease-1>", self._drag_end_cb)
            self.canvases.append(c)
            self._pan.append([0, 0])

        self.bind("<Left>",       lambda _e: self.previous_frame())
        self.bind("<Right>",      lambda _e: self.next_frame())
        self.bind("<MouseWheel>", self.mouse_zoom)
        self.focus_force()
        self.after(150, self.show_images)

    def toggle_pave(self):
        self.show_pave = not self.show_pave
        if self.show_pave:
            self.btn_pave.config(text="❌ ซ่อนข้อมูล/กราฟ")

            # โหลด series ครั้งแรกครั้งเดียว
            if not self._series and self.root_dir and self.run_name:
                self._series = read_pavement_series(self.root_dir, self.run_name, self.device)

            # pave bar
            self._pave_bar_holder.pack(fill="x")
            current_path = self._current_path()
            self._refresh_pave_bar(self._fetch_pave(current_path))

            # embedded chart
            ch = self._current_chainage()
            self._chart = EmbeddedChart(self._chart_holder, self._series, ch)
            self._chart.pack(fill="both", expand=True)
            self._chart_holder.pack(fill="x")

        else:
            self.btn_pave.config(text="📊 ดูข้อมูล/กราฟ")
            if self._pave_bar:
                self._pave_bar.destroy()
                self._pave_bar = None
            self._pave_bar_holder.pack_forget()
            if self._chart:
                self._chart.destroy()
                self._chart = None
            self._chart_holder.pack_forget()

    def _current_path(self):
        for col, (_, paths, _) in enumerate(self.slot_groups):
            if paths:
                return paths[self.indices[col] % len(paths)]
        return None

    def _camera_for_col(self, col: int) -> str:
        if col >= len(self.slot_groups):
            return "ROW"
        label, _paths, meta = self.slot_groups[col]
        if isinstance(meta, dict) and meta.get("camera"):
            return str(meta["camera"]).upper()
        label_upper = label.upper()
        if "PAVE" in label_upper or "PHOTO" in label_upper:
            return "PAVE"
        if "VIDEO" in label_upper:
            return "ROW"
        return "ROW"

    def _path_chainage(self, path: Path | None, camera: str) -> float | None:
        if not path:
            return None
        frame_num = frame_number_from_path(path)
        if frame_num is None:
            return None
        return frame_to_chainage(frame_num, camera)

    def _current_chainage(self) -> float:
        path = self._current_path()
        if not path:
            return 0.0
        frame_num = frame_number_from_path(path)
        if frame_num is None:
            return 0.0
        camera = self._camera_for_col(0)
        return frame_to_chainage(frame_num, camera)

    def _drag_start_cb(self, event, col: int):
        self._drag_start = (col, event.x, event.y)

    def _drag_move_cb(self, event, col: int):
        if self._drag_start and self.zoom > 1.01:
            _, sx, sy = self._drag_start
            self._pan[col][0] += event.x - sx
            self._pan[col][1] += event.y - sy
            self._drag_start = (col, event.x, event.y)
            # redraw เฉพาะ canvas นั้น
            idx  = self.indices[col] % len(self.slot_groups[col][1]) if self.slot_groups[col][1] else 0
            path = self.slot_groups[col][1][idx] if self.slot_groups[col][1] else None
            ph   = self._render_one(self.canvases[col], path, pan=self._pan[col])
            if ph:
                # replace photo ref
                if col < len(self.photos):
                    self.photos[col] = ph
                else:
                    self.photos.append(ph)

    def _drag_end_cb(self, _event):
        self._drag_start = None

    def _on_resize(self, _e):
        if self._redraw_after_id:
            self.after_cancel(self._redraw_after_id)
        self._redraw_after_id = self.after(60, self._redraw_only)

    def _redraw_only(self):
        self._redraw_after_id = None
        self.photos.clear()
        for col, (_, paths, _) in enumerate(self.slot_groups):
            idx  = self.indices[col] % len(paths) if paths else 0
            path = paths[idx] if paths else None
            ph   = self._render_one(self.canvases[col], path, pan=self._pan[col])
            if ph:
                self.photos.append(ph)

    def _fetch_pave(self, path) -> dict:
        if not path or not self.root_dir or not self.run_name:
            return {}
        frame_num = frame_number_from_path(path)
        if frame_num is None:
            return {}
        camera = self._camera_for_col(0)
        return read_pavement_data(self.root_dir, self.run_name, self.device,
                                  frame_to_chainage(frame_num, camera))

    def _render_one(self, canvas: tk.Canvas, path,
                    pan=None) -> "ImageTk.PhotoImage | None":
        canvas.delete("all")
        cw = max(canvas.winfo_width(),  10)
        ch = max(canvas.winfo_height(), 10)
        if not path or not path.exists():
            canvas.create_rectangle(0, 0, cw, ch, fill="black", outline="black")
            canvas.create_text(cw // 2, ch // 2, text="Image not found", fill="white")
            return None
        try:
            img = Image.open(path)
        except Exception as exc:
            canvas.create_rectangle(0, 0, cw, ch, fill="black", outline="black")
            canvas.create_text(cw // 2, ch // 2, text=f"Cannot open image\n{path.name}\n{exc}",
                               fill="white", justify="center")
            return None
        scale = min(cw / img.width, ch / img.height) * self.zoom
        img = img.resize((max(1, int(img.width * scale)),
                          max(1, int(img.height * scale))), Image.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        px = pan[0] if pan else 0
        py = pan[1] if pan else 0
        canvas.create_image(cw // 2 + px, ch // 2 + py, anchor="center", image=photo)
        return photo

    def _refresh_pave_bar(self, pave_data: dict) -> None:
        if self._pave_bar:
            self._pave_bar.destroy()
        self._pave_bar = build_pave_bar(self._pave_bar_holder, pave_data, self.device)
        self._pave_bar.pack(fill="both", expand=True)

    def show_images(self):
        self.photos.clear()
        current_path = None
        for col, (label, paths, _) in enumerate(self.slot_groups):
            idx  = self.indices[col] % len(paths) if paths else 0
            path = paths[idx] if paths else None
            ph   = self._render_one(self.canvases[col], path, pan=self._pan[col])
            if ph:
                self.photos.append(ph)
            if col < len(self.title_vars):
                self.title_vars[col].set(path.name if path else "-")
            if current_path is None and path:
                current_path = path
        if self.show_pave:
            self._refresh_pave_bar(self._fetch_pave(current_path))
            if self._chart:
                self._chart.update_chainage(self._current_chainage())

    def _set_indices_for_chainage(self, chainage: float) -> None:
        for col, (_label, paths, _meta) in enumerate(self.slot_groups):
            if not paths:
                continue
            camera = self._camera_for_col(col)
            self.indices[col] = min(
                range(len(paths)),
                key=lambda i: abs((self._path_chainage(paths[i], camera) or chainage) - chainage),
            )

    def _step_chainage(self, direction: int) -> None:
        current = self._current_chainage()
        primary_camera = self._camera_for_col(0)
        step = ROW_CHAINAGE_INTERVAL if primary_camera in ("ROW", "VIDEO") else PAVE_CHAINAGE_INTERVAL
        self._set_indices_for_chainage(current + direction * step)
        self._pan = [[0, 0] for _ in self.slot_groups]
        self.show_images()

    def previous_frame(self):
        self._step_chainage(-1)

    def next_frame(self):
        self._step_chainage(1)

    def mouse_zoom(self, event):
        self.zoom *= 1.15 if event.delta > 0 else (1 / 1.15)
        if self.zoom <= 1.01:
            self.zoom = 1.0
            self._pan = [[0, 0] for _ in self.slot_groups]
        self.show_images()

    def zoom_in(self):  self.zoom *= 1.2; self.show_images()
    def zoom_out(self):
        self.zoom /= 1.2
        if self.zoom <= 1.01:
            self.zoom = 1.0
            self._pan = [[0, 0] for _ in self.slot_groups]
        self.show_images()


class FullImageViewer(tk.Toplevel):
    """Viewer ภาพเดี่ยว พร้อม info bar"""
    def __init__(self, parent, image_paths: list[Path], current_index: int = 0,
                 pave_data: dict | None = None,
                 root_dir: Path | None = None,
                 run_name: str = "",
                 device: str = "",
                 camera: str = "ROW"):
        super().__init__(parent)
        self.title("Image Viewer")
        self.image_paths = image_paths
        self.index       = current_index
        self.zoom        = 1.0
        self.pave_data   = pave_data or {}
        self.root_dir    = root_dir
        self.run_name    = run_name
        self.device      = device
        self.camera      = camera

        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="◀ Previous", command=self.previous_image).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Next ▶",     command=self.next_image).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Zoom +",     command=self.zoom_in).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Zoom -",     command=self.zoom_out).pack(side="left", padx=5)
        self.info_var = tk.StringVar()
        ttk.Label(toolbar, textvariable=self.info_var).pack(side="right", padx=10)

        # แถบ IRI/RUT/MPD ขอบล่างหน้าต่าง — pack ก่อน canvas เพื่อให้ได้พื้นที่
        self.show_pave  = False
        self._chart: "EmbeddedChart | None" = None
        self._series: dict = {}

        bottom_area = tk.Frame(self)
        bottom_area.pack(side="bottom", fill="x")

        self.btn_pave = ttk.Button(
            bottom_area,
            text="📊 ดูข้อมูล/กราฟ",
            command=self.toggle_pave
        )
        self.btn_pave.pack(pady=4)

        self._pave_bar_holder = tk.Frame(
            bottom_area,
            bg="#000000",
            highlightbackground="#444444",
            highlightthickness=1
        )
        self._chart_holder = tk.Frame(
            bottom_area,
            bg="#1a1a1a",
            highlightbackground="#444444",
            highlightthickness=1
        )

        self._pave_bar: tk.Frame | None = None

        self._redraw_after_id: str | None = None
        self._pan_x = 0   # offset จากการลาก
        self._pan_y = 0
        self._drag_start: tuple[int, int] | None = None

        self.canvas = tk.Canvas(self, bg="black", cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>",    self._on_canvas_configure)
        self.canvas.bind("<ButtonPress-1>",   self._on_drag_start)
        self.canvas.bind("<B1-Motion>",       self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.bind("<Left>",       lambda _e: self.previous_image())
        self.bind("<Right>",      lambda _e: self.next_image())
        self.bind("<MouseWheel>", self.mouse_zoom)
        self.focus_force()

        # ปรับขนาดหน้าต่างให้พอดีภาพแรก แล้ว render
        self._auto_size_window()

    def toggle_pave(self):
        self.show_pave = not self.show_pave

        if self.show_pave:
            self.btn_pave.config(text="❌ ซ่อนข้อมูล/กราฟ")

            # โหลด series ครั้งแรกครั้งเดียว
            if not self._series and self.root_dir and self.run_name:
                self._series = read_pavement_series(self.root_dir, self.run_name, self.device)

            # pave bar
            self._pave_bar_holder.pack(fill="x")
            path = self.image_paths[self.index]
            self._refresh_pave_bar(self._fetch_pave(path))

            # embedded chart
            ch = self._current_chainage()
            self._chart = EmbeddedChart(self._chart_holder, self._series, ch)
            self._chart.pack(fill="both", expand=True)
            self._chart_holder.pack(fill="x")

        else:
            self.btn_pave.config(text="📊 ดูข้อมูล/กราฟ")
            if self._pave_bar:
                self._pave_bar.destroy()
                self._pave_bar = None
            self._pave_bar_holder.pack_forget()
            if self._chart:
                self._chart.destroy()
                self._chart = None
            self._chart_holder.pack_forget()

    def _current_chainage(self) -> float:
        path = self.image_paths[self.index]
        frame_num = frame_number_from_path(path)
        if frame_num is None:
            return 0.0
        return frame_to_chainage(frame_num, self.camera)

    def _auto_size_window(self):
        """ปรับขนาดหน้าต่างให้พอดีกับภาพ แล้ว render ทันที (เปิดภาพครั้งเดียว)"""
        try:
            img = Image.open(self.image_paths[self.index])
            sw  = self.winfo_screenwidth()
            sh  = self.winfo_screenheight()
            max_w  = int(sw * 0.92)
            max_h  = int(sh * 0.88)
            bar_h  = 130
            tool_h = 40
            avail_h = max_h - bar_h - tool_h
            scale = min(max_w / img.width, avail_h / img.height, 1.0)
            win_w = max(800, int(img.width  * scale))
            win_h = max(600, int(img.height * scale) + bar_h + tool_h)
            x = (sw - win_w) // 2
            y = (sh - win_h) // 2
            self.geometry(f"{win_w}x{win_h}+{x}+{y}")
            self.update_idletasks()
            # ส่ง img ที่เปิดแล้วไปให้ _render_image ใช้เลย ไม่ต้องเปิดซ้ำ
            self._render_image_obj(img)
            self._draw_image_on_canvas()
            self.info_var.set(self.image_paths[self.index].name)
        except Exception:
            self.geometry("1080x800")
            self.update_idletasks()
            self.show_image()

    def _on_canvas_configure(self, _e):
        # เฉพาะตอน resize หน้าต่าง — redraw ภาพ (ไม่ query DB)
        self._schedule_redraw()

    def _schedule_redraw(self):
        if self._redraw_after_id:
            self.after_cancel(self._redraw_after_id)
        self._redraw_after_id = self.after(60, self._redraw_only)

    def _redraw_only(self):
        self._redraw_after_id = None
        path = self.image_paths[self.index]
        self._render_image(path)
        self._draw_image_on_canvas()

    def _refresh_pave_bar(self, pave_data: dict) -> None:
        if self._pave_bar:
            self._pave_bar.destroy()
        self._pave_bar = build_pave_bar(self._pave_bar_holder, pave_data, self.device)
        self._pave_bar.pack(fill="both", expand=True)

    def _fetch_pave(self, path: Path) -> dict:
        """ดึง pave_data ตาม frame ของภาพปัจจุบัน"""
        if not self.root_dir or not self.run_name:
            return self.pave_data
        frame_num = frame_number_from_path(path)
        if frame_num is None:
            return self.pave_data
        chainage = frame_to_chainage(frame_num, self.camera)
        return read_pavement_data(self.root_dir, self.run_name, self.device, chainage)

    def _on_drag_start(self, event):
        self._drag_start = (event.x, event.y)

    def _on_drag_move(self, event):
        if self._drag_start and self.zoom > 1.01:
            dx = event.x - self._drag_start[0]
            dy = event.y - self._drag_start[1]
            self._pan_x += dx
            self._pan_y += dy
            self._drag_start = (event.x, event.y)
            self._draw_image_on_canvas()

    def _on_drag_end(self, _event):
        self._drag_start = None

    def _clamp_pan(self, img_w: int, img_h: int):
        """จำกัด pan ไม่ให้ภาพออกนอก canvas มากเกิน"""
        cw = max(self.canvas.winfo_width(),  10)
        ch = max(self.canvas.winfo_height(), 10)
        max_px = max(0, (img_w - cw) // 2 + 20)
        max_py = max(0, (img_h - ch) // 2 + 20)
        self._pan_x = max(-max_px, min(max_px, self._pan_x))
        self._pan_y = max(-max_py, min(max_py, self._pan_y))

    def _draw_image_on_canvas(self):
        if not hasattr(self, "_current_photo") or self._current_photo is None:
            return
        cw = max(self.canvas.winfo_width(),  10)
        ch = max(self.canvas.winfo_height(), 10)
        self.canvas.delete("all")
        self.canvas.create_image(cw // 2 + self._pan_x,
                                 ch // 2 + self._pan_y,
                                 anchor="center", image=self._current_photo)

    def _render_image(self, path: Path) -> None:
        """Load, scale และ store ภาพ (ไม่แตะ pan)"""
        self._render_image_obj(Image.open(path))

    def _render_image_obj(self, img: "Image.Image") -> None:
        """Scale และ store img object ที่เปิดแล้ว — ใช้เมื่อมี img อยู่แล้วเพื่อไม่เปิดซ้ำ"""
        cw   = max(self.canvas.winfo_width(),  10)
        ch   = max(self.canvas.winfo_height(), 10)
        scale = min(cw / img.width, ch / img.height) * self.zoom
        img   = img.resize((max(1, int(img.width * scale)),
                            max(1, int(img.height * scale))), Image.LANCZOS)
        self._current_photo = ImageTk.PhotoImage(img)
        self.photo = self._current_photo   # keep ref
        self._clamp_pan(img.width, img.height)

    def mouse_zoom(self, event):
        self.zoom *= 1.15 if event.delta > 0 else (1 / 1.15)
        if self.zoom <= 1.01:
            self.zoom = 1.0
            self._pan_x = 0
            self._pan_y = 0
        path = self.image_paths[self.index]
        self._render_image(path)
        self._draw_image_on_canvas()

    def show_image(self):
        path = self.image_paths[self.index]
        # reset pan เมื่อเปลี่ยนภาพ
        self._pan_x = 0
        self._pan_y = 0
        self._render_image(path)
        self._draw_image_on_canvas()
        self.info_var.set(path.name)
        # query DB เฉพาะตอน pave bar เปิดอยู่ — ไม่ทำ I/O โดยไม่จำเป็น
        if self.show_pave:
            self._refresh_pave_bar(self._fetch_pave(path))
            if self._chart:
                self._chart.update_chainage(self._current_chainage())

    def previous_image(self):
        self.index = (self.index - 1) % len(self.image_paths); self.show_image()

    def next_image(self):
        self.index = (self.index + 1) % len(self.image_paths); self.show_image()

    def zoom_in(self):  self.zoom *= 1.2; self.show_image()
    def zoom_out(self): self.zoom /= 1.2; self.show_image()


# ── Main application ──────────────────────────────────────────────────────────
class ImagesViewer(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        for font_name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(font_name).configure(size=12)

        self.title("Images Viewer")
        self.geometry("1180x760")
        self.minsize(980, 620)

        self.base_dir:    Path | None       = None
        self.root_dir:    Path | None       = None
        self.survey_dirs: list[Path]        = []
        self.runs:        list[str]         = []
        self.links:       list[LinkRecord]  = []
        self.links_by_run: dict[str, list[LinkRecord]] = {}
        self.current_images: list[ImageTk.PhotoImage]  = []
        self.gallery_images: list[ImageTk.PhotoImage]  = []
        self.all_image_paths: list[Path]    = []

        threading.Thread(target=check_for_update, args=(APP_VERSION, self), daemon=True).start()
        self._build_ui()

    # ── UI ────────────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        self.folder_var = tk.StringVar(value="ยังไม่ได้เลือกโฟลเดอร์")
        ttk.Button(top, text="📂 เลือกโฟลเดอร์",
                   command=self.choose_folder).grid(row=0, column=0, sticky="w")
        ttk.Label(top, textvariable=self.folder_var).grid(row=0, column=1, padx=8, sticky="w")
        ttk.Label(top, text="อุปกรณ์").grid(row=0, column=2, padx=(18, 4), sticky="w")
        self.device_var = tk.StringVar(value="")
        self.device_combo = ttk.Combobox(top, textvariable=self.device_var,
                                         values=list(DEVICE_CONFIGS.keys()), width=14, state="readonly")
        self.device_combo.grid(row=0, column=3, sticky="w")
        self.device_combo.bind("<<ComboboxSelected>>", lambda _e: self.device_changed())
        ttk.Button(top, text="⊙ ค้นหา",
                   command=self.start_search).grid(row=0, column=4, padx=(12, 0), sticky="w")

        ttk.Label(top, text="survey_data").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.survey_var   = tk.StringVar()
        self.survey_combo = ttk.Combobox(top, textvariable=self.survey_var, width=30, state="readonly")
        self.survey_combo.grid(row=1, column=1, columnspan=3, padx=8, sticky="w", pady=(6, 0))
        self.survey_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_survey_selected())

        search = ttk.LabelFrame(self, text="ค้นหา Chainage", padding=10)
        search.pack(fill="x", padx=10, pady=(0, 0))
        ttk.Label(search, text="Chainage").grid(row=0, column=0, sticky="w")
        self.chainage_var   = tk.StringVar()
        self.chainage_entry = ttk.Entry(search, textvariable=self.chainage_var, width=16)
        self.chainage_entry.grid(row=0, column=1, padx=6, sticky="w")
        self.chainage_entry.bind("<Return>", lambda _e: self.search_single_chainage())
        ttk.Button(search, text="ค้นหา", command=self.search_single_chainage).grid(row=0, column=2, padx=6)

        # ── ส่วนเลือกรัน (fixed — ไม่เลื่อน) ────────────────────────────────
        run_bar = ttk.LabelFrame(self, text="เลือกรัน / KeyCode_Raw", padding=8)
        run_bar.pack(fill="x", padx=10, pady=(4, 0))
        self.status_var = tk.StringVar(value="เลือกโฟลเดอร์เพื่อเริ่ม")
        ttk.Label(run_bar, textvariable=self.status_var).pack(fill="x")
        controls = ttk.Frame(run_bar)
        controls.pack(fill="x", pady=(4, 0))
        ttk.Label(controls, text="Run").pack(side="left")
        self.selected_run_var = tk.StringVar()
        self.selected_run_combo = ttk.Combobox(controls, textvariable=self.selected_run_var,
                                               width=18, state="readonly")
        self.selected_run_combo.pack(side="left", padx=6)
        self.selected_run_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_run_selected())
        self.link_count_var = tk.StringVar()
        ttk.Label(controls, textvariable=self.link_count_var).pack(side="left", padx=12)

        ttk.Label(self, text=f"Images Viewer V.{APP_VERSION}", foreground="gray",
                  anchor="e").pack(side="bottom", fill="x", padx=8, pady=(0, 4))

        # ── scroll area เริ่มตั้งแต่ link sections ────────────────────────────
        self.main_scroll = ScrollFrame(self)
        self.main_scroll.pack(fill="both", expand=True)
        inner = self.main_scroll.inner
        inner.columnconfigure(0, weight=1)

        self.preview_frame = ttk.Frame(inner, padding=(10, 6))

        self.bottom_frame = ttk.Frame(inner)
        self.bottom_frame.pack(fill="x", padx=10, pady=4)
        self.bottom_frame.columnconfigure(0, weight=1)

        self.gallery_frame = ttk.Frame(self.bottom_frame)
        self.gallery_frame.pack(fill="x")
        self.gallery_frame.columnconfigure(0, weight=1)

        self.bind_all("<MouseWheel>", self._on_mousewheel)

    def _on_mousewheel(self, event: tk.Event) -> None:
        self.main_scroll.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    # ── Folder / survey / device ──────────────────────────────────────────────
    def choose_folder(self) -> None:
        drives  = ["F:\\", "G:\\", "E:\\", "D:\\"]
        initial = next((d for d in drives if Path(d).exists()), str(Path.home()))
        selected = filedialog.askdirectory(title="เลือกโฟลเดอร์ที่เก็บ survey_data", initialdir=initial)
        if not selected:
            return
        self.base_dir    = Path(selected)
        self.survey_dirs = find_survey_folders(self.base_dir)
        if not self.survey_dirs:
            self.root_dir = None
            self.folder_var.set(str(self.base_dir))
            messagebox.showwarning("ไม่พบข้อมูล", "ไม่พบโฟลเดอร์ survey_data_YYYYMMDD")
            return
        self.survey_combo["values"] = [d.name for d in self.survey_dirs]
        self.survey_var.set(self.survey_dirs[0].name)
        self._apply_survey(self.survey_dirs[0])

    def on_survey_selected(self) -> None:
        name  = self.survey_var.get()
        found = next((d for d in self.survey_dirs if d.name == name), None)
        if found:
            self._apply_survey(found)

    def _apply_survey(self, survey_path: Path) -> None:
        self.root_dir = survey_path
        self.folder_var.set(f"{self.base_dir} -> {survey_path.name}")
        detected = self.detect_device_type()
        if detected in DEVICE_CONFIGS:
            self.device_var.set(detected)
        self.status_var.set("เลือกอุปกรณ์แล้วกด ⊙ ค้นหา")

    def device_changed(self) -> None:
        if self.root_dir:
            self.status_var.set("กด ⊙ ค้นหา เพื่อโหลดข้อมูล")

    def start_search(self) -> None:
        if not self.root_dir:
            messagebox.showwarning("ยังไม่มีโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ก่อน"); return
        if not self.device_var.get():
            messagebox.showwarning("ยังไม่ได้เลือกอุปกรณ์", "กรุณาเลือกอุปกรณ์ก่อนกดค้นหา"); return
        self.chainage_var.set("")
        self.clear_previews()
        self.scan_runs()
        self.load_links()

    def get_device_cameras(self) -> tuple[str, ...]:
        return ("VIDEO", "PHOTO") if self.device_var.get() == "LCMS" else ("ROW", "PAVE")

    def detect_device_type(self) -> str | None:
        if not self.root_dir:
            return None
        if (self.root_dir / "ROW").exists()   and (self.root_dir / "PAVE").exists():  return "TPL"
        if (self.root_dir / "VIDEO").exists() and (self.root_dir / "PHOTO").exists(): return "LCMS"
        return "Unknown"

    def validate_device_structure(self) -> bool:
        return self.detect_device_type() == self.device_var.get()

    def scan_runs(self) -> None:
        if not self.validate_device_structure():
            self.runs = []
            self.selected_run_combo["values"] = []
            return
        run_names = set()
        for camera in self.get_device_cameras():
            cam_dir = self.root_dir / camera
            if cam_dir.exists():
                try:
                    run_names.update(p.name for p in cam_dir.iterdir() if p.is_dir())
                except PermissionError:
                    pass
        data_dir = self.root_dir / "Data"
        if data_dir.exists():
            try:
                run_names.update(natural_run_name(p) for p in data_dir.glob("*.mdb"))
            except PermissionError:
                pass
        self.runs = sorted(r for r in run_names if re.match(r"^\d{8}_\d+$", r))

    def load_links(self) -> None:
        detected = self.detect_device_type()
        selected = self.device_var.get()
        if detected != selected:
            self.links, self.links_by_run = [], {}
            self.selected_run_combo["values"] = []
            self.selected_run_var.set("")
            self.status_var.set("ไม่พบภาพ โปรดเลือกอุปกรณ์ให้ถูกต้อง")
            messagebox.showwarning("อุปกรณ์ไม่ตรง", f"ข้อมูลนี้เป็น {detected}\n")
            return
        self.links, warning = read_keycode_links(self.root_dir)
        self.links_by_run   = {}
        for link in self.links:
            self.links_by_run.setdefault(link.run_name, []).append(link)
        self.refresh_run_dropdown()
        if warning and not self.links:
            self.status_var.set(warning)
        elif warning:
            self.status_var.set(f"อ่าน KeyCode_Raw ได้ {len(self.links)} รายการ แต่มีคำเตือน: {warning}")
        else:
            self.status_var.set(
                f"ใช้ข้อมูล {self.root_dir.name} | พบ {len(self.runs)} run | อ่าน KeyCode_Raw ได้ {len(self.links)} รายการ")

    # ── Run selection ─────────────────────────────────────────────────────────
    def refresh_run_dropdown(self) -> None:
        self.selected_run_combo["values"] = self.runs
        if not self.runs:
            self.selected_run_var.set("")
            self.link_count_var.set("")
            self.render_run_gallery("")
            return
        self.selected_run_var.set(self.runs[0])
        self.on_run_selected()

    def on_run_selected(self) -> None:
        run_name = self.selected_run_var.get()
        self.link_count_var.set(f"พบ link_id {len(self.links_by_run.get(run_name, []))} รายการ")
        self.chainage_var.set("")
        self.clear_previews()
        self.render_run_gallery(run_name)

    # ── Slots ─────────────────────────────────────────────────────────────────
    def make_slots(self, run_name: str, values: list[tuple[str, float]]) -> list[ImageSlot]:
        if not self.root_dir:
            return []
        slots = []
        for label, chainage in values:
            for camera in self.get_device_cameras():
                is_pave = camera in ("PAVE", "PHOTO")
                if is_pave:
                    frame = max(1, int(round(chainage / PAVE_CHAINAGE_INTERVAL)) + PAVE_FRAME_OFFSET)
                elif self.device_var.get() == "LCMS":
                    frame = max(1, int(round(chainage / 5)))
                else:
                    frame = chainage_to_frame(chainage, camera)
                slots.append(ImageSlot(label, camera, run_name, chainage, frame,
                                       find_frame_image(self.root_dir, run_name, camera, frame)))
        return slots

    def _get_pave(self, run_name: str, chainage: float) -> dict:
        if not self.root_dir:
            return {}
        return read_pavement_data(self.root_dir, run_name, self.device_var.get(), chainage)

    # ── Image viewer helpers ──────────────────────────────────────────────────
    def get_folder_images(self, image_path: Path) -> list[Path]:
        def frame_number(p: Path) -> int:
            m = re.search(r"(\d+)$", p.stem)
            return int(m.group(1)) if m else 0
        try:
            return sorted(
                [p for p in image_path.parent.iterdir()
                 if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS],
                key=frame_number,
            )
        except PermissionError:
            return []

    def get_camera_images(self, run_name: str, camera: str) -> list[Path]:
        if not self.root_dir:
            return []
        camera = camera.upper()
        roots: list[Path] = []
        if camera == "VIDEO":
            roots = [self.root_dir / "VIDEO" / run_name]
        elif camera == "PHOTO":
            photo_root = self.root_dir / "PHOTO"
            roots = [photo_root / f"Lcms_{run_name}", photo_root / run_name]
            if photo_root.exists():
                try:
                    roots.extend([d for d in photo_root.iterdir() if d.is_dir() and d.name.endswith(run_name)])
                except PermissionError:
                    pass
        else:
            roots = [self.root_dir / camera / run_name]

        seen: set[Path] = set()
        images: list[Path] = []
        for root in roots:
            if not root.exists():
                continue
            try:
                found = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS]
            except PermissionError:
                continue
            for p in found:
                if p not in seen:
                    seen.add(p)
                    images.append(p)

        def frame_number(p: Path) -> int:
            n = frame_number_from_path(p)
            return n if n is not None else 0

        return sorted(images, key=frame_number)

    def open_single_viewer(self, path: Path, pave_data: dict | None = None,
                           camera: str = "ROW") -> None:
        images = self.get_folder_images(path)
        if not images:
            return
        run_name = self.selected_run_var.get() or (self.runs[0] if self.runs else "")
        FullImageViewer(self, images, images.index(path) if path in images else 0,
                        pave_data=pave_data,
                        root_dir=self.root_dir,
                        run_name=run_name,
                        device=self.device_var.get(),
                        camera=camera)

    def open_multi_viewer(self, slots: list[ImageSlot]) -> None:
        run_name = slots[0].run_name if slots else (self.runs[0] if self.runs else "")

        # รวม slots camera เดียวกันไว้ใน column เดียว — ROW 1 col, PAVE 1 col
        camera_order: list[str] = []
        camera_slots: dict[str, list[ImageSlot]] = {}
        for slot in slots:
            cam = slot.camera
            if cam not in camera_slots:
                camera_order.append(cam)
                camera_slots[cam] = []
            camera_slots[cam].append(slot)

        slot_groups: list[tuple[str, list[Path], dict]] = []
        init_indices: list[int] = []

        for cam in camera_order:
            slot = camera_slots[cam][0]
            label = cam if slot.label == "Chainage" else f"{slot.label} {cam}"
            target_ch = slot.chainage

            # โหลด image list จาก folder ของ slot หรือ camera folder
            if slot.path and slot.path.exists():
                images = self.get_folder_images(slot.path)
            else:
                images = self.get_camera_images(run_name, cam)

            # sync index โดย chainage ที่ใกล้ target_ch ที่สุด
            if images:
                idx = min(
                    range(len(images)),
                    key=lambda i, c=cam, ch=target_ch: abs(
                        frame_to_chainage(frame_number_from_path(images[i]) or 0, c) - ch
                    ),
                )
            else:
                idx = 0

            slot_groups.append((label, images, {"camera": cam}))
            init_indices.append(idx)

        MultiImageViewer(self, slot_groups, init_indices,
                         root_dir=self.root_dir,
                         run_name=run_name,
                         device=self.device_var.get())

    def open_chart(self, run_name: str, initial_chainage: float = 0.0) -> None:
        self.status_var.set(f"กำลังโหลดข้อมูลกราฟ {run_name}...")
        self.update_idletasks()
        series = read_pavement_series(self.root_dir, run_name, self.device_var.get())
        self.status_var.set(f"ใช้ข้อมูล {self.root_dir.name}")
        PaveChartWindow(self, run_name, series, initial_chainage)

    # ── Rendering ─────────────────────────────────────────────────────────────
    def clear_previews(self) -> None:
        for child in self.preview_frame.winfo_children():
            child.destroy()
        self.current_images.clear()
        self.preview_frame.pack_forget()

    def search_single_chainage(self) -> None:
        chainage = parse_number(self.chainage_var.get())
        if chainage is None:
            messagebox.showerror("Chainage", "กรุณากรอกเลข Chainage"); return
        run_name = self.selected_run_var.get() or (self.runs[0] if self.runs else "")
        if not run_name:
            messagebox.showerror("Run", "ยังไม่พบ run ในโฟลเดอร์"); return
        self.chainage_var.set("")
        self.render_previews(self.make_slots(run_name, [("Chainage", chainage)]))

    def render_previews(self, slots: list[ImageSlot]) -> None:
        self.clear_previews()
        self.preview_frame.pack(fill="x", padx=10, pady=(6, 0), before=self.bottom_frame)
        pair_frame = ttk.LabelFrame(self.preview_frame, text="Chainage", padding=6)
        pair_frame.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        # pave_data โหลด lazy เฉพาะตอนกด "📊 ดูข้อมูล" — ไม่ query DB ตอนสร้าง preview
        self.render_pair_card(pair_frame, slots, 315, 190, self.current_images)

    def render_run_gallery(self, run_name: str) -> None:
        for child in self.gallery_frame.winfo_children():
            child.destroy()
        self.gallery_images.clear()
        self.all_image_paths.clear()
        self.gallery_frame.columnconfigure(0, weight=1)

        if not run_name:
            ttk.Label(self.gallery_frame, text="ยังไม่มี Run").grid(sticky="w", padx=4, pady=4)
            return
        links = self.links_by_run.get(run_name, [])
        if not links:
            ttk.Label(self.gallery_frame,
                      text="ยังไม่มีข้อมูล link_id จาก Access สำหรับ run นี้").grid(sticky="w", padx=4, pady=4)
            return

        for row_index, link in enumerate(links):
            section = ttk.LabelFrame(
                self.gallery_frame,
                text=f"{link.link_id} | Chainage_Start/End {link.chainage_start:g} - {link.chainage_end:g}",
                padding=8,
            )
            section.grid(row=row_index, column=0, sticky="ew", padx=4, pady=6)
            section.columnconfigure(0, weight=1)
            section.columnconfigure(1, weight=1)

            start_slots = self.make_slots(run_name, [("Start", link.chainage_start)])
            end_slots   = self.make_slots(run_name, [("End",   link.chainage_end)])

            for col_idx, (label, slots) in enumerate([
                ("Start", start_slots),
                ("End",   end_slots),
            ]):
                group = ttk.LabelFrame(section, text=label, padding=6)
                group.grid(row=0, column=col_idx, sticky="nsew", padx=6, pady=4)
                self.render_pair_card(group, slots, 260, 160, self.gallery_images)

    def render_pair_card(self, parent: ttk.Frame, slots: list[ImageSlot],
                         width: int, height: int, store: list,
                         pave_data: dict | None = None) -> None:
        pave_data = pave_data or {}
        img_row = ttk.Frame(parent)
        img_row.pack()

        valid_slots: list[ImageSlot] = []
        for col, slot in enumerate(slots):
            cell = ttk.Frame(img_row, padding=4)
            cell.grid(row=0, column=col, padx=4)
            ttk.Label(cell,
                      text=f"{slot.camera}\nChainage {slot.chainage:g} | Frame {slot.frame:05d}",
                      justify="center").pack()
            if slot.path and slot.path.exists():
                if slot.path not in self.all_image_paths:
                    self.all_image_paths.append(slot.path)
                valid_slots.append(slot)
                ttk.Label(cell, text=slot.path.name, foreground="gray",
                          wraplength=width, justify="center").pack(pady=(2, 2))
                img = Image.open(slot.path)
                img.thumbnail((width, height))
                photo = ImageTk.PhotoImage(img)
                store.append(photo)
                ttk.Button(cell, image=photo,
                           command=lambda p=slot.path, cam=slot.camera:
                               self.open_single_viewer(p, None, cam)).pack(pady=2)
            else:
                ttk.Label(cell, text="ไม่พบรูป", width=22, anchor="center").pack(pady=30)

        if valid_slots:
            ttk.Button(parent, text="เปิดรูป",
                       command=lambda s=slots: self.open_multi_viewer(s)).pack(fill="x", pady=(4, 0))


def main() -> int:
    ImagesViewer().mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
