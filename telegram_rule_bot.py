#!/usr/bin/env python3
"""Poll Telegram for rule-performance questions and answer from local CSV data."""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from traffic_evaluator import (
    DailyRow,
    aggregate_daily,
    baseline,
    classify,
    detect_anomalies,
    format_money,
    format_percent,
    format_rate,
    format_ratio,
    load_csv_files,
    parse_day,
    percent_delta,
    safe_divide,
)


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def telegram_api(bot_token: str, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None
    headers = {}
    if payload is not None:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/{method}",
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Telegram API failed with HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise SystemExit(f"Telegram API failed: {error.reason}") from error
    if not result.get("ok"):
        raise SystemExit(f"Telegram API returned error: {result}")
    return result


def send_message(bot_token: str, chat_id: str, text: str) -> None:
    telegram_api(
        bot_token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text[:3900],
            "disable_web_page_preview": "true",
        },
    )


def build_evaluations(rows: list[DailyRow], report_day: date) -> list[dict[str, Any]]:
    by_rule: dict[str, list[DailyRow]] = defaultdict(list)
    for row in rows:
        by_rule[row.rule_id].append(row)

    evaluations: list[dict[str, Any]] = []
    for rule_rows in by_rule.values():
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
    return evaluations


def rule_title(row: DailyRow) -> str:
    return f"{row.rule_name} ({row.rule_id})"


def compact_rule(item: dict[str, Any]) -> str:
    row = item["row"]
    return (
        f"{rule_title(row)}\n"
        f"Class: {item['classification']} | Action: {item['action']}\n"
        f"Profit: {format_money(row.profit)} | ROI: {format_ratio(row.roi)} | Revenue: {format_money(row.revenue)} | Cost: {format_money(row.cost)}\n"
        f"Clicks: {row.clicks:,.0f} | Conv: {row.conversions:,.0f} | CVR: {format_rate(row.cvr)}\n"
        f"Approval: {format_rate(row.approval_rate)} | Refund: {format_rate(row.refund_rate)} | Chargeback: {format_rate(row.chargeback_rate)}\n"
        f"CVR vs 7d: {format_percent(item['cvr_vs_7d'])} | CVR vs 30d: {format_percent(item['cvr_vs_30d'])}\n"
        f"Anomalies: {', '.join(item['anomalies']) if item['anomalies'] else 'none'}"
    )


def help_text() -> str:
    return (
        "Traffic rule commands:\n"
        "/summary - portfolio KPI\n"
        "/best - best performing rule\n"
        "/top - top profitable rules\n"
        "/losing - rules losing money\n"
        "/scale, /watch, /reduce, /pause, /keep - rules by class\n"
        "/rule RULE_ID - details for one rule\n"
        "/help - show commands"
    )


def answer_command(text: str, evaluations: list[dict[str, Any]], report_day: date) -> str:
    command = text.strip()
    lowered = command.lower()
    if not command or lowered in {"/help", "help"}:
        return help_text()

    if lowered.startswith("/rule") or lowered.startswith("rule "):
        parts = command.split(maxsplit=1)
        if len(parts) == 1:
            return "Send /rule RULE_ID, for example /rule 12345."
        query = parts[1].strip().lower()
        matches = [
            item
            for item in evaluations
            if query == item["row"].rule_id.lower() or query in item["row"].rule_name.lower()
        ]
        if not matches:
            return f"No rule matched {parts[1].strip()} for {report_day.isoformat()}."
        return compact_rule(sorted(matches, key=lambda item: item["row"].profit, reverse=True)[0])

    if lowered in {"/best", "best"}:
        best = max(evaluations, key=lambda item: (item["row"].profit, item["row"].roi or 0, item["row"].conversions))
        return "Best performing rule\n\n" + compact_rule(best)

    if lowered in {"/summary", "summary"}:
        total_cost = sum(item["row"].cost for item in evaluations)
        total_revenue = sum(item["row"].revenue for item in evaluations)
        total_profit = total_revenue - total_cost
        counts: dict[str, int] = defaultdict(int)
        for item in evaluations:
            counts[item["classification"]] += 1
        return (
            f"Traffic summary for {report_day.isoformat()}\n"
            f"Rules: {len(evaluations)}\n"
            f"Cost: {format_money(total_cost)}\n"
            f"Revenue: {format_money(total_revenue)}\n"
            f"Profit: {format_money(total_profit)}\n"
            f"Blended ROI: {format_ratio(safe_divide(total_revenue, total_cost))}\n"
            f"SCALE: {counts['SCALE']} | KEEP: {counts['KEEP']} | WATCH: {counts['WATCH']} | REDUCE: {counts['REDUCE']} | PAUSE: {counts['PAUSE']}"
        )

    if lowered in {"/top", "top"}:
        top = sorted(evaluations, key=lambda item: item["row"].profit, reverse=True)[:5]
        return "Top profitable rules\n\n" + "\n\n".join(compact_rule(item) for item in top)

    if lowered in {"/losing", "losing"}:
        losing = [item for item in evaluations if item["row"].profit < 0]
        if not losing:
            return "No rules are losing money for the current report day."
        bottom = sorted(losing, key=lambda item: item["row"].profit)[:5]
        return "Rules losing money\n\n" + "\n\n".join(compact_rule(item) for item in bottom)

    class_match = re.fullmatch(r"/?(scale|keep|watch|reduce|pause)", lowered)
    if class_match:
        classification = class_match.group(1).upper()
        group = [item for item in evaluations if item["classification"] == classification]
        if not group:
            return f"No {classification} rules for {report_day.isoformat()}."
        group = sorted(group, key=lambda item: item["row"].profit, reverse=True)[:8]
        return f"{classification} rules\n\n" + "\n\n".join(compact_rule(item) for item in group)

    return "I did not recognize that command.\n\n" + help_text()


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer Telegram questions about traffic rules.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--date", help="Report date, defaults to latest date in CSV files")
    parser.add_argument("--state", type=Path, default=Path("reports/telegram_rule_bot_state.json"))
    parser.add_argument("--env", type=Path, default=Path(".env"))
    args = parser.parse_args()

    load_env_file(args.env)
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not bot_token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN environment variable")
    if not chat_id:
        raise SystemExit("Missing TELEGRAM_CHAT_ID environment variable")

    args.state.parent.mkdir(parents=True, exist_ok=True)
    state = json.loads(args.state.read_text(encoding="utf-8")) if args.state.exists() else {}
    offset = state.get("offset")
    payload: dict[str, Any] = {"timeout": 0, "allowed_updates": json.dumps(["message"])}
    if offset:
        payload["offset"] = offset
    updates = telegram_api(bot_token, "getUpdates", payload).get("result", [])

    rows = aggregate_daily(load_csv_files(args.data_dir))
    report_day = parse_day(args.date) if args.date else max(row.day for row in rows)
    evaluations = build_evaluations(rows, report_day)

    max_update_id = offset - 1 if offset else None
    for update in updates:
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            max_update_id = update_id if max_update_id is None else max(max_update_id, update_id)
        message = update.get("message") or {}
        incoming_chat_id = str((message.get("chat") or {}).get("id", ""))
        if incoming_chat_id != str(chat_id):
            continue
        text = (message.get("text") or "").strip()
        if not text:
            continue
        send_message(bot_token, chat_id, answer_command(text, evaluations, report_day))

    if max_update_id is not None:
        args.state.write_text(json.dumps({"offset": max_update_id + 1}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
