#!/usr/bin/env python3
"""Read-only daily evaluator for traffic rule performance.

Input: one or more CSV files with rule-level daily metrics.
Output: a Markdown report with ROI, baselines, anomalies, classifications,
and recommended actions.
"""

from __future__ import annotations

import argparse
import csv
import math
import mimetypes
import os
import re
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean, pstdev
from typing import Iterable


MERGED_REQUIRED_COLUMNS = {
    "date",
    "rule_id",
    "rule_name",
    "cost",
    "revenue",
    "clicks",
    "conversions",
}

TRAFFIC_REQUIRED_COLUMNS = {"date", "partner_id", "rule_id", "clicks", "cost"}
CONVERSION_REQUIRED_COLUMNS = {
    "date",
    "partner_id",
    "rule_id",
    "conversions",
    "approved_conversions",
    "revenue",
    "refunds",
    "chargebacks",
}
RULE_REQUIRED_COLUMNS = {
    "rule_id",
    "partner_id",
    "geo",
    "device",
    "payout_model",
    "payout_amount",
    "daily_cap",
    "status",
}


def _pdf_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _markdown_to_plain_text(markdown: str) -> list[str]:
    lines: list[str] = []
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = line.replace("**", "").replace("__", "").replace(chr(96), "")
        lines.append(line)
    return lines


def write_simple_pdf(markdown: str, output_path: Path) -> None:
    """Write a dependency-free, readable PDF version of the Markdown report."""
    page_width = 612
    page_height = 792
    margin = 54
    line_height = 14
    max_chars = 92
    lines: list[str] = []

    for line in _markdown_to_plain_text(markdown):
        if not line:
            lines.append("")
            continue
        words = line.split()
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if len(candidate) <= max_chars:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)

    lines_per_page = (page_height - 2 * margin) // line_height
    pages = [lines[index : index + lines_per_page] for index in range(0, len(lines), lines_per_page)] or [[]]

    objects: list[str] = []

    def add_object(body: str) -> int:
        objects.append(body)
        return len(objects)

    font_obj = add_object("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_refs: list[int] = []

    for page_lines in pages:
        text_commands = ["BT", "/F1 10 Tf", f"{margin} {page_height - margin} Td"]
        for index, line in enumerate(page_lines):
            if index:
                text_commands.append(f"0 -{line_height} Td")
            text_commands.append(f"({_pdf_escape(line)}) Tj")
        text_commands.append("ET")
        stream = "\n".join(text_commands)
        content_obj = add_object(f"<< /Length {len(stream.encode('latin-1', errors='replace'))} >>\nstream\n{stream}\nendstream")
        page_obj = add_object(
            f"<< /Type /Page /Parent {{PAGES}} 0 R /MediaBox [0 0 {page_width} {page_height}] "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> /Contents {content_obj} 0 R >>"
        )
        page_refs.append(page_obj)

    pages_body = "<< /Type /Pages /Kids [" + " ".join(f"{ref} 0 R" for ref in page_refs) + f"] /Count {len(page_refs)} >>"
    pages_obj = add_object(pages_body)
    catalog_obj = add_object(f"<< /Type /Catalog /Pages {pages_obj} 0 R >>")

    objects = [body.replace("{PAGES}", str(pages_obj)) for body in objects]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as file:
        file.write(b"%PDF-1.4\n")
        offsets = [0]
        for index, body in enumerate(objects, start=1):
            offsets.append(file.tell())
            file.write(f"{index} 0 obj\n{body}\nendobj\n".encode("latin-1", errors="replace"))
        xref_offset = file.tell()
        file.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        file.write(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            file.write(f"{offset:010d} 00000 n \n".encode("ascii"))
        file.write(
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_obj} 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
        )


@dataclass(frozen=True)
class DailyRow:
    source_file: str
    day: date
    partner_id: str
    rule_id: str
    rule_name: str
    geo: str
    device: str
    payout_model: str
    payout_amount: float
    daily_cap: float
    status: str
    cost: float
    revenue: float
    clicks: float
    conversions: float
    approved_conversions: float
    refunds: float
    chargebacks: float

    @property
    def profit(self) -> float:
        return self.revenue - self.cost

    @property
    def roi(self) -> float | None:
        return safe_divide(self.revenue, self.cost)

    @property
    def cvr(self) -> float | None:
        return safe_divide(self.conversions, self.clicks)

    @property
    def approval_rate(self) -> float | None:
        return safe_divide(self.approved_conversions, self.conversions)

    @property
    def refund_rate(self) -> float | None:
        return safe_divide(self.refunds, self.approved_conversions)

    @property
    def chargeback_rate(self) -> float | None:
        return safe_divide(self.chargebacks, self.approved_conversions)


def safe_divide(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def parse_day(raw: str) -> date:
    raw = raw.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"unsupported date format: {raw!r}")


def parse_float(row: dict[str, str], key: str) -> float:
    raw = (row.get(key) or "0").strip().replace(",", "")
    if raw == "":
        return 0.0
    return float(raw)


def load_csv_files(data_dir: Path) -> list[DailyRow]:
    csv_files = sorted(data_dir.glob("*.csv"))
    if not csv_files:
        raise SystemExit(f"No .csv files found in {data_dir}")

    traffic_file = find_named_csv(csv_files, "traffic_events")
    conversions_file = find_named_csv(csv_files, "conversions")
    rules_file = find_named_csv(csv_files, "rules")
    if traffic_file and conversions_file and rules_file:
        return load_split_csv_files(traffic_file, conversions_file, rules_file)

    rows: list[DailyRow] = []
    for csv_file in csv_files:
        with csv_file.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            headers = set(reader.fieldnames or [])
            missing = MERGED_REQUIRED_COLUMNS - headers
            if missing:
                missing_list = ", ".join(sorted(missing))
                raise SystemExit(f"{csv_file.name} is missing required columns: {missing_list}")

            for raw_row in reader:
                rows.append(
                    DailyRow(
                        source_file=csv_file.name,
                        day=parse_day(raw_row["date"]),
                        partner_id=(raw_row.get("partner_id") or "").strip(),
                        rule_id=raw_row["rule_id"].strip(),
                        rule_name=raw_row["rule_name"].strip(),
                        geo=(raw_row.get("geo") or "").strip(),
                        device=(raw_row.get("device") or "").strip(),
                        payout_model=(raw_row.get("payout_model") or "").strip(),
                        payout_amount=parse_float(raw_row, "payout_amount"),
                        daily_cap=parse_float(raw_row, "daily_cap"),
                        status=(raw_row.get("status") or "").strip(),
                        cost=parse_float(raw_row, "cost"),
                        revenue=parse_float(raw_row, "revenue"),
                        clicks=parse_float(raw_row, "clicks"),
                        conversions=parse_float(raw_row, "conversions"),
                        approved_conversions=parse_float(raw_row, "approved_conversions"),
                        refunds=parse_float(raw_row, "refunds"),
                        chargebacks=parse_float(raw_row, "chargebacks"),
                    )
                )
    return rows


def find_named_csv(csv_files: list[Path], prefix: str) -> Path | None:
    matches = [path for path in csv_files if path.name.startswith(prefix)]
    return matches[0] if matches else None


def read_csv(path: Path, required_columns: set[str]) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        headers = set(reader.fieldnames or [])
        missing = required_columns - headers
        if missing:
            missing_list = ", ".join(sorted(missing))
            raise SystemExit(f"{path.name} is missing required columns: {missing_list}")
        return list(reader)


def load_split_csv_files(traffic_file: Path, conversions_file: Path, rules_file: Path) -> list[DailyRow]:
    traffic_rows = read_csv(traffic_file, TRAFFIC_REQUIRED_COLUMNS)
    conversion_rows = read_csv(conversions_file, CONVERSION_REQUIRED_COLUMNS)
    rule_rows = read_csv(rules_file, RULE_REQUIRED_COLUMNS)

    rules = {
        (row["partner_id"].strip(), row["rule_id"].strip()): row
        for row in rule_rows
    }
    conversions = {
        (parse_day(row["date"]), row["partner_id"].strip(), row["rule_id"].strip()): row
        for row in conversion_rows
    }

    rows: list[DailyRow] = []
    for traffic in traffic_rows:
        day = parse_day(traffic["date"])
        partner_id = traffic["partner_id"].strip()
        rule_id = traffic["rule_id"].strip()
        conversion = conversions.get((day, partner_id, rule_id))
        rule = rules.get((partner_id, rule_id), {})
        if conversion is None:
            conversion = {}

        geo = (rule.get("geo") or traffic.get("geo") or "").strip()
        device = (rule.get("device") or traffic.get("device") or "").strip()
        rule_name = " / ".join(part for part in (geo, device, rule.get("payout_model", "")) if part)
        if not rule_name:
            rule_name = rule_id

        rows.append(
            DailyRow(
                source_file=f"{traffic_file.name}, {conversions_file.name}, {rules_file.name}",
                day=day,
                partner_id=partner_id,
                rule_id=rule_id,
                rule_name=rule_name,
                geo=geo,
                device=device,
                payout_model=(rule.get("payout_model") or "").strip(),
                payout_amount=parse_float(rule, "payout_amount"),
                daily_cap=parse_float(rule, "daily_cap"),
                status=(rule.get("status") or "").strip(),
                cost=parse_float(traffic, "cost"),
                revenue=parse_float(conversion, "revenue"),
                clicks=parse_float(traffic, "clicks"),
                conversions=parse_float(conversion, "conversions"),
                approved_conversions=parse_float(conversion, "approved_conversions"),
                refunds=parse_float(conversion, "refunds"),
                chargebacks=parse_float(conversion, "chargebacks"),
            )
        )
    return rows


def aggregate_daily(rows: Iterable[DailyRow]) -> list[DailyRow]:
    grouped: dict[tuple[date, str], list[DailyRow]] = defaultdict(list)
    for row in rows:
        grouped[(row.day, row.rule_id)].append(row)

    aggregated: list[DailyRow] = []
    for (day, rule_id), group in grouped.items():
        first = group[0]
        aggregated.append(
            DailyRow(
                source_file=", ".join(sorted({row.source_file for row in group})),
                day=day,
                partner_id=first.partner_id,
                rule_id=rule_id,
                rule_name=first.rule_name,
                geo=first.geo,
                device=first.device,
                payout_model=first.payout_model,
                payout_amount=first.payout_amount,
                daily_cap=first.daily_cap,
                status=first.status,
                cost=sum(row.cost for row in group),
                revenue=sum(row.revenue for row in group),
                clicks=sum(row.clicks for row in group),
                conversions=sum(row.conversions for row in group),
                approved_conversions=sum(row.approved_conversions for row in group),
                refunds=sum(row.refunds for row in group),
                chargebacks=sum(row.chargebacks for row in group),
            )
        )
    return sorted(aggregated, key=lambda row: (row.day, row.rule_id))


def percent_delta(current: float | None, baseline_value: float | None) -> float | None:
    if current is None or baseline_value in (None, 0):
        return None
    return (current - baseline_value) / baseline_value


def baseline(rows: list[DailyRow], metric: str) -> float | None:
    values = [getattr(row, metric) for row in rows]
    values = [value for value in values if value is not None and not math.isnan(value)]
    if not values:
        return None
    return mean(values)


def z_score(current: float | None, rows: list[DailyRow], metric: str) -> float | None:
    values = [getattr(row, metric) for row in rows]
    values = [value for value in values if value is not None and not math.isnan(value)]
    if len(values) < 3:
        return None
    std = pstdev(values)
    if std == 0:
        return None
    return (current - mean(values)) / std if current is not None else None


def detect_anomalies(current: DailyRow, history_7d: list[DailyRow]) -> list[str]:
    anomalies: list[str] = []
    checks = {
        "cost": "spend",
        "conversions": "conversions",
        "cvr": "CVR",
        "roi": "ROI",
        "refund_rate": "refund rate",
        "chargeback_rate": "chargeback rate",
    }
    for metric, label in checks.items():
        current_value = getattr(current, metric)
        score = z_score(current_value, history_7d, metric)
        delta = percent_delta(current_value, baseline(history_7d, metric))
        if score is not None and abs(score) >= 2:
            anomalies.append(f"{label} z-score {score:+.1f}")
        elif delta is not None and abs(delta) >= 0.35 and current.clicks >= 100:
            anomalies.append(f"{label} changed {format_percent(delta)} vs 7d")
    return anomalies


def classify(current: DailyRow, cvr_vs_7d: float | None, anomalies: list[str]) -> tuple[str, str]:
    roi = current.roi
    refund_spike = current.refund_rate is not None and current.refund_rate >= 0.12
    chargeback_spike = current.chargeback_rate is not None and current.chargeback_rate >= 0.03
    falling_cvr = cvr_vs_7d is not None and cvr_vs_7d <= -0.15
    low_confidence = current.clicks < 100 or current.conversions < 5

    if roi is None:
        return "WATCH", "Cost is zero or missing; verify tracking before acting."
    if roi < 0.7 or refund_spike or chargeback_spike:
        return "PAUSE", "Pause or cap tightly until loss/quality issue is investigated."
    if roi < 0.9 or falling_cvr:
        return "REDUCE", "Reduce cap/budget and monitor conversion quality."
    if roi < 1.0 or anomalies:
        return "WATCH", "Keep live, but review anomaly and wait for more confirmation."
    if low_confidence:
        return "WATCH", "Signal is promising but sample size is still low."
    if roi > 1.3 and not anomalies and not falling_cvr:
        return "SCALE", "Increase cap/budget gradually while monitoring quality."
    return "KEEP", "Maintain current settings and keep monitoring trend."


def format_money(value: float) -> str:
    return "$" + f"{value:,.2f}"


def format_ratio(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def format_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:+.1f}%"


def format_rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    table = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    table.extend("| " + " | ".join(row) + " |" for row in rows)
    return table


def rule_label(row: DailyRow) -> str:
    return f"{row.rule_name} ({row.rule_id})"


def evaluate(rows: list[DailyRow], report_day: date) -> str:
    by_rule: dict[str, list[DailyRow]] = defaultdict(list)
    for row in rows:
        by_rule[row.rule_id].append(row)

    evaluations = []
    for rule_id, rule_rows in by_rule.items():
        current_matches = [row for row in rule_rows if row.day == report_day]
        if not current_matches:
            continue
        current = current_matches[0]
        history_7d = [row for row in rule_rows if report_day - timedelta(days=7) <= row.day < report_day]
        history_30d = [row for row in rule_rows if report_day - timedelta(days=30) <= row.day < report_day]

        cvr_7d = baseline(history_7d, "cvr")
        cvr_30d = baseline(history_30d, "cvr")
        cvr_vs_7d = percent_delta(current.cvr, cvr_7d)
        cvr_vs_30d = percent_delta(current.cvr, cvr_30d)
        anomalies = detect_anomalies(current, history_7d)
        classification, action = classify(current, cvr_vs_7d, anomalies)
        evaluations.append(
            {
                "row": current,
                "classification": classification,
                "action": action,
                "cvr_vs_7d": cvr_vs_7d,
                "cvr_vs_30d": cvr_vs_30d,
                "anomalies": anomalies,
                "history_7d_count": len(history_7d),
                "history_30d_count": len(history_30d),
            }
        )

    if not evaluations:
        raise SystemExit(f"No rows found for report date {report_day.isoformat()}")

    order = {"SCALE": 0, "PAUSE": 1, "REDUCE": 2, "WATCH": 3, "KEEP": 4}
    evaluations.sort(key=lambda item: (order[item["classification"]], -(item["row"].profit)))

    counts = defaultdict(int)
    for item in evaluations:
        counts[item["classification"]] += 1

    total_cost = sum(item["row"].cost for item in evaluations)
    total_revenue = sum(item["row"].revenue for item in evaluations)
    total_profit = total_revenue - total_cost
    total_roi = safe_divide(total_revenue, total_cost)
    best_rule = max(evaluations, key=lambda item: (item["row"].profit, item["row"].roi or 0, item["row"].conversions))
    best_row = best_rule["row"]

    lines = [
        f"# Traffic Performance Agent - Daily Report ({report_day.isoformat()})",
        "",
        "## Best Performing Rule KPI",
        "",
        "### Rule Snapshot",
        *markdown_table(
            ["Rule", "Classification", "Profit", "ROI", "Revenue", "Cost", "Clicks", "Conversions", "CVR"],
            [
                [
                    rule_label(best_row),
                    best_rule["classification"],
                    format_money(best_row.profit),
                    format_ratio(best_row.roi),
                    format_money(best_row.revenue),
                    format_money(best_row.cost),
                    f"{best_row.clicks:,.0f}",
                    f"{best_row.conversions:,.0f}",
                    format_rate(best_row.cvr),
                ]
            ],
        ),
        "",
        "### Baselines and Quality",
        *markdown_table(
            ["CVR vs 7-day", "CVR vs 30-day", "Approval Rate", "Refund Rate", "Chargeback Rate", "Anomalies", "Recommended Action"],
            [
                [
                    format_percent(best_rule["cvr_vs_7d"]),
                    format_percent(best_rule["cvr_vs_30d"]),
                    format_rate(best_row.approval_rate),
                    format_rate(best_row.refund_rate),
                    format_rate(best_row.chargeback_rate),
                    "; ".join(best_rule["anomalies"]) if best_rule["anomalies"] else "none",
                    best_rule["action"],
                ]
            ],
        ),
        "",
        "## Executive Summary",
        "",
        "### Portfolio KPI",
        *markdown_table(
            ["Rules Evaluated", "Total Cost", "Total Revenue", "Total Profit", "Blended ROI"],
            [[str(len(evaluations)), format_money(total_cost), format_money(total_revenue), format_money(total_profit), format_ratio(total_roi)]],
        ),
        "",
        "### Classification Counts",
        *markdown_table(
            ["SCALE", "KEEP", "WATCH", "REDUCE", "PAUSE"],
            [[str(counts["SCALE"]), str(counts["KEEP"]), str(counts["WATCH"]), str(counts["REDUCE"]), str(counts["PAUSE"])]],
        ),
        "",
        "## Rule Performance",
        "",
        "### Top Profitable Rules",
    ]

    profitable = sorted(evaluations, key=lambda item: item["row"].profit, reverse=True)[:5]
    lines.extend(
        markdown_table(
            ["Rule", "Classification", "Profit", "ROI", "Revenue", "Cost", "CVR"],
            [
                [
                    rule_label(item["row"]),
                    item["classification"],
                    format_money(item["row"].profit),
                    format_ratio(item["row"].roi),
                    format_money(item["row"].revenue),
                    format_money(item["row"].cost),
                    format_rate(item["row"].cvr),
                ]
                for item in profitable
            ],
        )
    )

    lines.extend(["", "### Rules Losing Money"])
    losing = [item for item in evaluations if item["row"].profit < 0]
    if losing:
        lines.extend(
            markdown_table(
                ["Rule", "Classification", "Profit", "ROI", "Action"],
                [
                    [
                        rule_label(item["row"]),
                        item["classification"],
                        format_money(item["row"].profit),
                        format_ratio(item["row"].roi),
                        item["action"],
                    ]
                    for item in sorted(losing, key=lambda item: item["row"].profit)[:10]
                ],
            )
        )
    else:
        lines.extend(markdown_table(["Status"], [["None"]]))

    lines.extend(["", "## Recommended Actions"])
    for classification in ("SCALE", "KEEP", "WATCH", "REDUCE", "PAUSE"):
        group = [item for item in evaluations if item["classification"] == classification]
        if not group:
            continue
        lines.extend(
            [
                "",
                f"### {classification}",
                *markdown_table(
                    [
                        "Rule",
                        "Profit",
                        "ROI",
                        "CVR",
                        "CVR vs 7-day",
                        "CVR vs 30-day",
                        "Quality",
                        "Anomalies",
                        "Recommended Action",
                        "Data Confidence",
                    ],
                    [
                        [
                            rule_label(item["row"]),
                            format_money(item["row"].profit),
                            format_ratio(item["row"].roi),
                            format_rate(item["row"].cvr),
                            format_percent(item["cvr_vs_7d"]),
                            format_percent(item["cvr_vs_30d"]),
                            (
                                f"approval {format_rate(item['row'].approval_rate)}; "
                                f"refund {format_rate(item['row'].refund_rate)}; "
                                f"chargeback {format_rate(item['row'].chargeback_rate)}"
                            ),
                            "; ".join(item["anomalies"]) if item["anomalies"] else "none",
                            item["action"],
                            f"{item['history_7d_count']} prior 7-day rows; {item['history_30d_count']} prior 30-day rows",
                        ]
                        for item in group
                    ],
                ),
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def send_telegram_document(
    document_path: Path,
    caption: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> None:
    bot_token = bot_token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")

    if not bot_token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN environment variable")
    if not chat_id:
        raise SystemExit("Missing TELEGRAM_CHAT_ID environment variable")
    if not document_path.exists():
        raise SystemExit(f"Telegram document does not exist: {document_path}")

    boundary = f"----traffic-agent-{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(document_path.name)[0] or "application/octet-stream"
    body = bytearray()

    def add_field(name: str, value: str) -> None:
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.extend(value.encode("utf-8"))
        body.extend(b"\r\n")

    add_field("chat_id", chat_id)
    add_field("caption", caption)

    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        (
            f'Content-Disposition: form-data; name="document"; filename="{document_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode()
    )
    body.extend(document_path.read_bytes())
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())

    request = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendDocument",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status >= 300:
                raise SystemExit(f"Telegram send failed with HTTP {response.status}")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Telegram send failed with HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise SystemExit(f"Telegram send failed: {error.reason}") from error


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate daily traffic rule performance from CSV files.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="Directory containing .csv files")
    parser.add_argument("--date", help="Report date, defaults to latest date found in the CSV files")
    parser.add_argument("--output", type=Path, default=Path("reports/daily_report.md"), help="Markdown report path")
    parser.add_argument("--pdf-output", type=Path, help="Optional PDF report path to generate")
    parser.add_argument("--telegram-pdf", type=Path, help="Optional PDF report path to send to Telegram")
    parser.add_argument(
        "--telegram-caption",
        default="Traffic Performance Agent - Daily Report",
        help="Caption to use when sending the PDF to Telegram",
    )
    args = parser.parse_args()

    rows = aggregate_daily(load_csv_files(args.data_dir))
    report_day = parse_day(args.date) if args.date else max(row.day for row in rows)
    report = evaluate(rows, report_day)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    print(f"Wrote {args.output}")

    if args.pdf_output:
        write_simple_pdf(report, args.pdf_output)
        print(f"Wrote {args.pdf_output}")

    if args.telegram_pdf:
        send_telegram_document(args.telegram_pdf, args.telegram_caption)
        print(f"Sent {args.telegram_pdf} to Telegram")


if __name__ == "__main__":
    main()
