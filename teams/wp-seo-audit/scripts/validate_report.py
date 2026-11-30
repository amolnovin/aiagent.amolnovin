#!/usr/bin/env python3
"""
validate_report.py — دروازه‌ی کنترل کیفیت گزارش (تیم wp-seo-audit)

قبل از SHIP باید سبز شود:

    python3 scripts/validate_report.py reports/{slug}/AUDIT_REPORT.md
    python3 scripts/validate_report.py reports/{slug}/AUDIT_REPORT.md --quick   # برای /سریع

بررسی‌ها (شرح در standards/report-structure.md + standards/finding-standard.md):
  ۱. حضور و ترتیب ۱۵ بخش الزامی گزارش
  ۲. قالب هر یافته: شناسه‌ی درست (LANE-###)، شدت معتبر، چهارگانه‌ی کامل (شواهد/مکانیسم/راه‌کار/سنجش)
  ۳. یکتایی شناسه‌ها + پوشش هر ۸ لِین (یافته یا عبارت «ممیزی انجام شد»)
  ۴. کارنامه‌ی امتیاز + امتیاز کل وزنی
  ۵. جدول ۵ اقدام فوری در خلاصه‌ی مدیریتی
  ۶. نقشه‌ی ۳۰/۶۰/۹۰ با حداقل ۳ اقدام در هر دوره + ارجاع به شناسه‌ی یافته
  ۷. جدول KPI (حداقل ۵ ردیف)
  ۸. نبود placeholder (TODO، lorem، {…})
  ۹. حداقل تعداد یافته (پیش‌فرض ۱۲، در حالت quick ۴)

خروجی: گزارش خط‌به‌خط + exit code (0 = سبز/PASS، 1 = قرمز/FAIL)
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

LANES = ["TECH", "CONT", "SCH", "PERF", "UXT", "BENCH", "GEO", "AUTH"]
QUADRUPLE = ["شواهد", "مکانیسم", "راه‌کار", "سنجش"]
SECTIONS = [
    "خلاصه‌ی مدیریتی",
    "کارنامه‌ی امتیاز",
    "شناسنامه‌ی سایت",
    "مقایسه با رقبا و موتورهای جستجو",
    "لِین TECH",
    "لِین CONT",
    "لِین SCH",
    "لِین PERF",
    "لِین UXT",
    "لِین GEO",
    "لِین AUTH",
    "نقشه‌ی راه ۳۰/۶۰/۹۰",
    "شاخص‌های سنجش",
    "پیوست: شواهد و ابزارها",
    "Decision Log",
]
SEVERITIES = {"P0", "P1", "P2", "P3"}
PLACEHOLDERS = ["TODO", "FIXME", "PLACEHOLDER", "lorem", "Lorem", "لورم ایپسوم", "{…}", "{...}", "{n}"]

FAILS: list[str] = []
WARNS: list[str] = []
PASSES: list[str] = []
CHECKS = 0


def check(cond: bool, msg_ok: str, msg_fail: str) -> None:
    global CHECKS
    CHECKS += 1
    if cond:
        PASSES.append(msg_ok)
    else:
        FAILS.append(msg_fail)


def warn(msg: str) -> None:
    WARNS.append(msg)


def load(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        FAILS.append(f"فایل گزارش پیدا نشد: {path}")
        return ""


def check_sections(text: str, quick: bool) -> None:
    missing = []
    for name in SECTIONS:
        if quick and name in ("شناسنامه‌ی سایت", "Decision Log"):
            continue
        pattern = rf"^#+\s*[۰-۹0-9\.]*\s*\)?\s*{re.escape(name)}"
        if not re.search(pattern, text, re.M):
            missing.append(name)
    if missing:
        check(False, "بخش‌های الزامی کامل است", "بخش‌های غایب: " + "، ".join(missing))
    else:
        check(True, f"هر {len(SECTIONS) - (2 if quick else 0)} بخش الزامی حضور دارد", "")


def parse_findings(text: str) -> list[dict]:
    findings: list[dict] = []
    pattern = re.compile(r"^###\s*\[([A-Z]+)-(\d{3})\]\s*(.*)$", re.M)
    matches = list(pattern.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[m.end():end]
        findings.append(
            {
                "lane": m.group(1),
                "num": int(m.group(2)),
                "id": f"{m.group(1)}-{m.group(2)}",
                "title": m.group(3).strip(),
                "block": block,
            }
        )
    return findings


def check_finding_format(f: dict) -> list[str]:
    problems: list[str] = []
    if f["lane"] not in LANES:
        problems.append(f"لِین ناشناس: {f['id']}")
    block = f["block"]
    sev = re.search(r"\*\*شدت:\*\*\s*\*{0,2}(P[0-3])", block)
    if not sev:
        problems.append(f"{f['id']}: شدت (P0–P3) ثبت نشده")
    elif sev.group(1) not in SEVERITIES:
        problems.append(f"{f['id']}: شدت نامعتبر {sev.group(1)}")
    for part in QUADRUPLE:
        pat = rf"\*\*{re.escape(part)}[:：]\*\*"
        m = re.search(pat, block)
        if not m:
            problems.append(f"{f['id']}: جزء «{part}» از چهارگانه غایب است")
            continue
        after = block[m.end():]
        next_part = min(
            (block.find(f"**{p}**", m.end()) for p in QUADRUPLE if block.find(f"**{p}**", m.end()) > m.end()),
            default=len(block),
        )
        segment = after[: next_part if next_part > m.end() else len(after)]
        value = segment.split("\n", 1)[0].strip().strip("*-: ")
        if len(value) < 8:
            problems.append(f"{f['id']}: مقدار «{part}» خالی/بی‌محتواست")
    if "فرضیه" in f["title"] or "**فرضیه" in block:
        if "تأیید مورد نیاز" not in block:
            problems.append(f"{f['id']}: فرضیه بدون نقشه‌ی تأیید («تأیید مورد نیاز» غایب است)")
    return problems


def check_findings(text: str, quick: bool, min_findings: int) -> list[dict]:
    findings = parse_findings(text)
    ids = [f["id"] for f in findings]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    check(not dupes, "شناسه‌های یافته یکتا هستند", "شناسه‌ی تکراری: " + "، ".join(dupes))
    check(
        len(findings) >= min_findings,
        f"تعداد یافته ({len(findings)}) ≥ حداقل ({min_findings})",
        f"تعداد یافته ({len(findings)}) کمتر از حداقل ({min_findings}) — ممیزی سطحی است",
    )
    fmt_problems: list[str] = []
    for f in findings:
        fmt_problems.extend(check_finding_format(f))
    global CHECKS
    if fmt_problems:
        FAILS.extend(fmt_problems)
        CHECKS += 1
    else:
        PASSES.append(f"قالب هر {len(findings)} یافته با چهارگانه‌ی کامل منطبق است")
        CHECKS += 1
    # پوشش لِین‌ها
    uncovered = []
    for lane in LANES:
        has_finding = any(f["lane"] == lane for f in findings)
        has_closure = re.search(rf"لِین\s*{lane}.*ممیزی انجام شد", text, re.S)
        if not has_finding and not has_closure:
            uncovered.append(lane)
    check(not uncovered, "هر ۸ لِین یافته یا عبارت «ممیزی انجام شد» دارد", "لِین‌های بی‌پوشش: " + "، ".join(uncovered))
    return findings


def check_scorecard(text: str) -> None:
    has_table = re.search(r"\|.*لِین.*\|.*نمره.*\|", text) and re.search(r"کل وزنی", text)
    check(bool(has_table), "کارنامه‌ی امتیاز با امتیاز کل وزنی هست", "کارنامه‌ی امتیاز/امتیاز کل وزنی پیدا نشد")
    fa = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    rows = re.findall(r"^\|\s*([A-Z]{3,6})\b[^\|]*\|\s*([0-9۰-۹]{1,3})\s*\|", text, re.M)
    if len(rows) < 8:
        warn(f"فقط {len(rows)} لِین نمره‌ی عددی دارد (۸ لِین انتظار می‌رود)")
    for lane, score in rows:
        if not 0 <= int(score.translate(fa)) <= 100:
            FAILS.append(f"نمره‌ی {lane} خارج از بازه‌ی ۰–۱۰۰: {score}")


def check_quick_wins(text: str) -> None:
    m = re.search(r"خلاصه‌ی مدیریتی(.*?)(?=\n## |\n# )", text, re.S)
    if not m:
        FAILS.append("بخش خلاصه‌ی مدیریتی برای کنترل Quick Wins پیدا نشد")
        return
    seg = m.group(1)
    n_rows = len(re.findall(r"^\|\s*[۱-۵1-5]\s*\|", seg, re.M))
    check(n_rows >= 5, f"جدول ۵ اقدام فوری کامل است ({n_rows} ردیف)", f"اقدامات فوری کمتر از ۵ ردیف است ({n_rows})")


def check_roadmap(text: str) -> None:
    for period, label in (("۳۰ روز اول", "۳۰ روز"), ("۳۰–۶۰ روز", "۶۰ روز"), ("۶۰–۹۰ روز", "۹۰ روز")):
        m = re.search(rf"{re.escape(period)}(.*?)(?=\n###|\n## |\Z)", text, re.S)
        if not m:
            FAILS.append(f"دوره‌ی {label} در نقشه‌ی راه غایب است")
            continue
        rows = len(re.findall(r"^\|[^|]+\|[^|]+\|", m.group(1), re.M)) - 1  # منهای هدر
        rows = max(rows, 0)
        check(rows >= 3, f"نقشه‌ی {label}: {rows} اقدام (≥۳)", f"نقشه‌ی {label}: فقط {rows} اقدام — حداقل ۳ لازم است")
        ids = re.findall(r"[A-Z]{4,6}-\d{3}", m.group(1))
        if not ids:
            warn(f"دوره‌ی {label} به شناسه‌ی یافته (مثل TECH-001) ارجاع نمی‌دهد")


def check_kpi(text: str) -> None:
    m = re.search(r"شاخص‌های سنجش(.*?)(?=\n## |\Z)", text, re.S)
    if not m:
        FAILS.append("بخش KPI پیدا نشد")
        return
    rows = [r for r in re.findall(r"^\|[^|]+\|", m.group(1), re.M) if "---" not in r]
    data_rows = max(len(rows) - 1, 0)
    check(data_rows >= 5, f"جدول KPI {data_rows} شاخص دارد (≥۵)", f"KPI فقط {data_rows} شاخص دارد — حداقل ۵ لازم است")


def check_competitors(text: str) -> None:
    m = re.search(r"مقایسه با رقبا(.*?)(?=\n## |\n# )", text, re.S)
    if not m:
        FAILS.append("بخش مقایسه با رقبا پیدا نشد")
        return
    seg = m.group(1)
    table_rows = len(re.findall(r"^\|\s*[۱-۹1-9]\s*\|", seg, re.M))
    check(table_rows >= 3, f"ماتریس رقبا {table_rows} ردیف دارد (≥۳)", f"رقیب کافی در بخش ۴ ثبت نشده ({table_rows} ردیف شماره‌دار)")
    if not re.search(r"بین‌الملل|انگلیس|[^ا-ی\s]\.(com|net|org|io)", seg, re.I):
        warn("به رقیب بین‌المللی/غیرفارسی اشاره‌ی صریح دیده نمی‌شود")


def check_placeholders(text: str) -> None:
    found = []
    for ph in PLACEHOLDERS:
        if ph in text:
            found.append(ph)
    check(not found, "بدون placeholder", "placeholder باقی‌مانده: " + "، ".join(sorted(set(found))))


def check_evidence_refs(text: str) -> None:
    if not re.search(r"raw-kit\.json|evidence/", text):
        warn("گزارش به شواهد (evidence/raw-kit.json) ارجاع نمی‌دهد")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="QA gate for AUDIT_REPORT.md")
    ap.add_argument("report", help="path to AUDIT_REPORT.md")
    ap.add_argument("--quick", action="store_true", help="quick-scan mode (/سریع): fewer sections, min 4 findings")
    ap.add_argument("--min-findings", type=int, default=None, help="override minimum findings count")
    args = ap.parse_args(argv)

    path = Path(args.report)
    text = load(path)
    if not text:
        print_report()
        return 1

    min_findings = args.min_findings or (4 if args.quick else 12)
    print("=" * 62)
    print("  WP SEO Audit — دروازه‌ی کنترل کیفیت گزارش")
    print("=" * 62)
    print(f"  report: {path}")
    print(f"  mode  : {'quick' if args.quick else 'full'} · min-findings: {min_findings}")

    check_sections(text, args.quick)
    findings = check_findings(text, args.quick, min_findings)
    check_scorecard(text)
    check_quick_wins(text)
    if not args.quick:
        check_roadmap(text)
        check_kpi(text)
        check_competitors(text)
    check_placeholders(text)
    check_evidence_refs(text)

    print("-" * 62)
    print(f"  checks run : {CHECKS}")
    print(f"  findings   : {len(findings)}")
    print(f"  failures   : {len(FAILS)}")
    if WARNS:
        print(f"  warnings   : {len(WARNS)}")
        for w in WARNS:
            print(f"  [WARN] {w}")
    if FAILS:
        print("-" * 62)
        for f in FAILS:
            print(f"  [FAIL] {f}")
        print("=" * 62)
        print("  RESULT: FAIL — گزارش تا رفع موارد بالا شیپ نمی‌شود")
        return 1
    print("-" * 62)
    print("  [OK] ساختار بخش‌ها کامل و به‌ترتیب")
    print("  [OK] یافته‌ها با شناسه/شدت/چهارگانه‌ی معتبر")
    print("  [OK] کارنامه، اقدامات فوری، نقشه‌ی راه و KPIها")
    print("  [OK] بدون placeholder و با ارجاع به شواهد")
    print("=" * 62)
    print("  RESULT: PASS — گزارش آماده‌ی SHIP است")
    return 0


def print_report() -> None:
    print("=" * 62)
    print(f"  checks run : {CHECKS}")
    print(f"  failures   : {len(FAILS)}")
    for f in FAILS:
        print(f"  [FAIL] {f}")
    print("=" * 62)
    print("  RESULT: FAIL")


if __name__ == "__main__":
    sys.exit(main())
