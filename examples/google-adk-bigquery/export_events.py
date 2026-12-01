"""Export ADK BigQuery Agent Analytics events as JourneyGraph canonical JSON Lines.

Runs ``to_journeygraph.sql`` against the plugin's events table and writes one canonical
event per line. Needs ``google-cloud-bigquery`` and Application Default Credentials.

Usage: python export_events.py PROJECT.DATASET.TABLE OUT.jsonl --user-id ID
       [--since ISO_TIME] [--until ISO_TIME]
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from google.cloud import bigquery

SQL = Path(__file__).with_name("to_journeygraph.sql")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("table", help="PROJECT.DATASET.TABLE written by the plugin")
    parser.add_argument("out")
    parser.add_argument("--user-id", required=True, help="population to export")
    parser.add_argument("--since", help="ISO 8601 start time (default: 24 hours ago)")
    parser.add_argument("--until", help="ISO 8601 end time (default: now)")
    args = parser.parse_args()

    now = datetime.now(UTC)
    since = datetime.fromisoformat(args.since) if args.since else now - timedelta(days=1)
    until = datetime.fromisoformat(args.until) if args.until else now
    project = args.table.split(".", 1)[0]

    client = bigquery.Client(project=project)
    config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("start", "TIMESTAMP", since),
            bigquery.ScalarQueryParameter("end", "TIMESTAMP", until),
            bigquery.ScalarQueryParameter("user_id", "STRING", args.user_id),
        ]
    )
    job = client.query(SQL.read_text().replace("{table}", args.table), job_config=config)

    count = 0
    with Path(args.out).open("w", encoding="utf-8") as handle:
        for row in job.result():
            event = {key: value for key, value in dict(row).items() if value is not None}
            metadata = {k: v for k, v in event.pop("metadata", {}).items() if v is not None}
            if metadata:
                event["metadata"] = metadata
            handle.write(json.dumps(event) + "\n")
            count += 1
    print(f"{args.user_id}: {count} events, {job.total_bytes_processed or 0} bytes processed")


if __name__ == "__main__":
    main()
