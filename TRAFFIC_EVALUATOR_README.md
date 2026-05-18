# Traffic Performance Agent MVP

This is the first read-only version of the evaluator. It reads CSV files, calculates rule metrics, compares CVR against 7-day and 30-day baselines, detects anomalies, classifies each rule, and writes a Markdown report.

## 1. Put CSV files in `data/`

Create a `data/` directory and place your example CSV files there:

```bash
mkdir -p data
```

Required columns:

```text
date,rule_id,rule_name,cost,revenue,clicks,conversions
```

Optional quality columns:

```text
approved_conversions,refunds,chargebacks
```

The script accepts these date formats:

```text
YYYY-MM-DD
YYYY/MM/DD
MM/DD/YYYY
DD/MM/YYYY
```

## 2. Run the evaluator

Use the latest date found in the CSV files:

```bash
python3 traffic_evaluator.py --data-dir data --output reports/daily_report.md
```

Or evaluate a specific day:

```bash
python3 traffic_evaluator.py --data-dir data --date 2026-05-18 --output reports/daily_report.md
```

## 3. Review the report

Open:

```text
reports/daily_report.md
```

The report contains:

- Executive summary
- Top profitable rules
- Rules losing money
- Recommended actions
- Data confidence notes

## 4. Send the PDF to Telegram

Create a Telegram bot with @BotFather, then copy the bot token.

Get your target chat ID:

1. Send a message to your bot from the Telegram chat you want reports delivered to.
2. Open this URL in a browser, replacing <BOT_TOKEN>:

```text
https://api.telegram.org/bot<BOT_TOKEN>/getUpdates
```

3. Find chat.id in the response.

Set the credentials in your shell:

```bash
export TELEGRAM_BOT_TOKEN='your_bot_token_here'
export TELEGRAM_CHAT_ID='your_chat_id_here'
```

For scheduled delivery, the most reliable option is a local `.env` file:

```bash
cp .env.example .env
nano .env
chmod 600 .env
```

Send the already-generated PDF:

```bash
python3 traffic_evaluator.py --data-dir data --output reports/daily_report.md --telegram-pdf reports/daily_report.pdf --telegram-caption "Traffic Performance Agent - Daily Report"
```

Generate a fresh PDF and send it:

```bash
./run_daily_traffic_report.sh
```

The script does not store Telegram credentials. It reads them from environment variables.

## 5. Next extensions

After the output looks right on sample CSVs:

- Add email delivery.
- Move thresholds into a config file.
- Add tests with fixed sample data.
- Connect the real data export source.
