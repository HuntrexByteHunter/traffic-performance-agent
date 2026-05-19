# Traffic Performance Agent

Read-only daily evaluator for traffic rules. It calculates ROI, compares conversion rate against historical baselines, detects anomalies, classifies each rule, and generates a daily report that can be sent to Telegram as a PDF.

## Features

- Rule-level ROI, ROAS, profit, CVR, CPA, approval, refund, and chargeback metrics
- 7-day and 30-day baseline comparisons
- Simple anomaly detection for spend, conversions, CVR, and ROI
- Classifications: SCALE, KEEP, WATCH, REDUCE, PAUSE
- Markdown and PDF report output
- Telegram PDF delivery
- Telegram command replies for rule-specific questions

## Input Files

Place CSV files in the `data/` directory.

Expected files can include:

- `traffic_events*.csv`: traffic and cost data
- `conversions*.csv`: conversion, revenue, and quality data
- `rules*.csv`: rule metadata

Core columns:

```text
date, partner_id, rule_id, clicks, cost, conversions, approved_conversions, revenue, refunds, chargebacks
```

Rule metadata:

```text
rule_id, partner_id, geo, device, payout_model, payout_amount, daily_cap, status
```

## Run Locally

```bash
python3 traffic_evaluator.py \
  --data-dir data \
  --output reports/daily_report.md \
  --pdf-output reports/daily_report.pdf
```

Send the generated PDF to Telegram:

```bash
export TELEGRAM_BOT_TOKEN='your_bot_token_here'
export TELEGRAM_CHAT_ID='your_chat_id_here'

python3 traffic_evaluator.py \
  --data-dir data \
  --output reports/daily_report.md \
  --pdf-output reports/daily_report.pdf \
  --telegram-pdf reports/daily_report.pdf \
  --telegram-caption "Traffic Performance Agent - Daily Report"
```

Or use the wrapper:

```bash
./run_daily_traffic_report.sh
```

## Ask Questions From Telegram

Run the inbound Telegram responder:

```bash
./run_telegram_rule_bot.sh
```

Supported messages to the configured bot/chat:

- `/summary`: portfolio KPI
- `/best`: best performing rule
- `/top`: top profitable rules
- `/losing`: rules losing money
- `/scale`, `/watch`, `/reduce`, `/pause`, `/keep`: rules by classification
- `/rule RULE_ID`: details for one rule
- `/help`: command list

To poll every minute with system cron:

```cron
* * * * * /home/vboxuser/.openclaw/workspace/run_telegram_rule_bot.sh >> /home/vboxuser/.openclaw/workspace/reports/telegram_rule_bot.log 2>&1
```

## Schedule Daily

Example cron entry for 09:00 UTC:

```cron
0 9 * * * /home/vboxuser/.openclaw/workspace/run_daily_traffic_report.sh >> /home/vboxuser/.openclaw/workspace/reports/traffic_report_cron.log 2>&1
```

## Security Notes

- Keep `.env` out of git.
- Do not commit Telegram bot tokens.
- Review sample CSV files before publishing if they contain real partner or revenue data.
