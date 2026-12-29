from typing import Any

import pytest

from tracer.worker.analysis.errors import read_error

THROTTLED = {"symptoms": frozenset({"throttled"})}
CASES: list[tuple[str, str, set[str], dict[str, Any]]] = [
    (
        "worded denial",
        "PermissionDenied: nightly-sync-3 may not query finance.ledger_lines",
        {"permission"},
        {"identity": "nightly-sync-3", "tables": ("finance.ledger_lines",)},
    ),
    (
        "worded refusal",
        "job stopped: courier-svc is not permitted to read ops.dock_plan",
        {"permission"},
        {"identity": "courier-svc", "tables": ("ops.dock_plan",)},
    ),
    ("rate limit by status alone", "urllib.error.HTTPError: HTTP Error 429: back off", set(), THROTTLED),
    ("rate limit in words", "partner reply: request rate is above the agreed ceiling", set(), THROTTLED),
    (
        "bigquery name",
        "Unrecognized name: unit_price at [22:7]",
        {"name"},
        {"names": ("unit_price",), "line": 22, "column": 7},
    ),
    (
        "bigquery struct",
        "Field name region_code does not exist in STRUCT<id INT64, region STRING> at [5:14]",
        {"name"},
        {"names": ("region_code",), "line": 5},
    ),
    (
        "bigquery inside",
        "Name ship_ts not found inside o at [9:3]",
        {"name"},
        {"names": ("ship_ts",), "line": 9},
    ),
    (
        "bigquery table",
        "Not found: Table proj:sales.orders_v2 was not found in location EU",
        set(),
        {"tables": ("proj:sales.orders_v2",)},
    ),
    (
        "postgres column",
        'ERROR:  column "discount_pct" does not exist\nLINE 4:     sum(discount_pct) as d\n             ^',
        {"name"},
        {"names": ("discount_pct",), "line": 4},
    ),
    (
        "postgres qualified",
        "ERROR: column o.cust_ref does not exist at character 211",
        {"name"},
        {"names": ("cust_ref",)},
    ),
    (
        "postgres relation",
        'ERROR: relation "staging.invoices" does not exist',
        set(),
        {"tables": ("staging.invoices",)},
    ),
    (
        "spark unresolved",
        "[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column or function parameter with name `fare_amt` cannot be resolved. Did you mean one of the following? [`fare_amount`]; line 3 pos 11",
        {"name"},
        {"names": ("fare_amt",), "line": 3, "column": 11},
    ),
    (
        "spark legacy",
        "org.apache.spark.sql.AnalysisException: cannot resolve 'trip_km' given input columns: [id, trip_miles]; line 1 pos 7",
        {"name"},
        {"names": ("trip_km",), "line": 1},
    ),
    (
        "snowflake identifier",
        "SQL compilation error: error line 6 at position 15\ninvalid identifier 'LOYALTY_TIER'",
        {"name"},
        {"names": ("LOYALTY_TIER",), "line": 6, "column": 15},
    ),
    (
        "dbt wrapped",
        'Database Error in model fct_orders (models/marts/fct_orders.sql)\n  column "gross_amount" does not exist\n  LINE 12:     gross_amount - refunds',
        {"name"},
        {"names": ("gross_amount",), "line": 12},
    ),
    (
        "mysql jdbc",
        "java.sql.SQLSyntaxErrorException: Unknown column 'vat_code' in 'field list'",
        {"name"},
        {"names": ("vat_code",)},
    ),
    ("sqlserver", "Invalid column name 'StoreKey'.", {"name"}, {"names": ("StoreKey",)}),
    ("sqlite", "sqlite3.OperationalError: no such column: batch_no", {"name"}, {"names": ("batch_no",)}),
    (
        "pandas key",
        "Traceback (most recent call last):\n  File \"/app/load.py\", line 88, in transform\n    df['net'] = df['gross'] - df['tax_amt']\nKeyError: 'tax_amt'",
        {"name", "trace"},
        {"names": ("tax_amt",), "line": 88},
    ),
    ("pandas index", "KeyError: \"['promo_id'] not in index\"", {"name"}, {"names": ("promo_id",)}),
    (
        "free text removed",
        "the upstream export dropped things; field coupon_code was removed by the producer last night",
        {"name"},
        {"names": ("coupon_code",)},
    ),
    (
        "free text missing",
        "Job aborted: the settlement_date column is missing from the feed",
        {"name"},
        {"names": ("settlement_date",)},
    ),
    (
        "gcp permission",
        "403 Permission 'bigquery.tables.getData' denied on resource 'projects/p/datasets/raw/tables/events' for principal etl-runner@acme-data.iam.gserviceaccount.com",
        {"permission"},
        {"permission": "bigquery.tables.getData", "identity": "etl-runner@acme-data.iam.gserviceaccount.com"},
    ),
    (
        "bigquery access",
        "Access Denied: Table acme:raw.events: User does not have permission bigquery.tables.getData",
        {"permission"},
        {"permission": "bigquery.tables.getData", "tables": ("acme:raw.events",)},
    ),
    (
        "gcs access",
        "loader@proj-1.iam.gserviceaccount.com does not have storage.objects.get access to the Google Cloud Storage object.",
        {"permission"},
        {"permission": "storage.objects.get", "identity": "loader@proj-1.iam.gserviceaccount.com"},
    ),
    (
        "postgres permission",
        "ERROR: permission denied for table ledger_entries",
        {"permission"},
        {"tables": ("ledger_entries",)},
    ),
    (
        "postgres auth",
        'FATAL:  password authentication failed for user "report_ro"',
        {"permission"},
        {"identity": "report_ro"},
    ),
    (
        "snowflake privilege",
        "SQL access control error: Insufficient privileges to operate on table 'FACT_SALES'",
        {"permission"},
        {"tables": ("FACT_SALES",)},
    ),
    (
        "hdfs",
        'org.apache.hadoop.security.AccessControlException: Permission denied: user=spark, access=WRITE, inode="/warehouse/out"',
        {"permission"},
        {"identity": "spark", "permission": "WRITE"},
    ),
    ("http forbidden", "GET https://api.vendor.example/v2/rates returned 403 Forbidden", {"permission"}, {}),
    (
        "python permission",
        "PermissionError: [Errno 13] Permission denied: '/mnt/exports/out.csv'",
        {"permission"},
        {},
    ),
    (
        "k8s rbac",
        'secrets is forbidden: User "system:serviceaccount:etl:runner" cannot get resource "secrets" in API group "" in the namespace "etl"',
        {"permission"},
        {"identity": "system:serviceaccount:etl:runner", "permission": 'cannot get resource "secrets"'},
    ),
    (
        "postgres connect",
        'psycopg.OperationalError: connection failed: could not connect to server: Connection refused\n\tIs the server running on host "db-primary.internal" and accepting TCP/IP connections on port 5432?',
        {"connection"},
        {"host": "db-primary.internal"},
    ),
    (
        "dns",
        'could not translate host name "warehouse.corp.example" to address: Name or service not known',
        {"connection"},
        {"host": "warehouse.corp.example"},
    ),
    (
        "node dns",
        "Error: getaddrinfo ENOTFOUND files.partner.example",
        {"connection"},
        {"host": "files.partner.example"},
    ),
    (
        "java connect",
        "java.net.ConnectException: Connection refused (Connection refused) to broker-3.kafka.internal:9092",
        {"connection"},
        {"host": "broker-3.kafka.internal", "port": 9092},
    ),
    (
        "java unknown host",
        "java.net.UnknownHostException: metastore.svc.cluster.local",
        {"connection"},
        {"host": "metastore.svc.cluster.local"},
    ),
    (
        "python timeout",
        "requests.exceptions.ConnectTimeout: HTTPSConnectionPool(host='sftp.vendor.example', port=443): Max retries exceeded",
        {"connection"},
        {"host": "sftp.vendor.example"},
    ),
    (
        "envoy",
        "upstream connect error or disconnect/reset before headers. reset reason: connection failure",
        {"connection"},
        {},
    ),
    (
        "java heap",
        'Exception in thread "main" java.lang.OutOfMemoryError: Java heap space',
        {"resource_limit", "trace"},
        {"limit": "Java heap space"},
    ),
    (
        "yarn",
        "Container killed by YARN for exceeding physical memory limits. 9.1 GB of 8 GB physical memory used.",
        {"resource_limit"},
        {"limit": "8 GB"},
    ),
    ("k8s oom", "Last State: Terminated  Reason: OOMKilled  Exit Code: 137", {"resource_limit"}, {}),
    (
        "bigquery resources",
        "Resources exceeded during query execution: The query could not be executed in the allotted memory. Peak usage: 112% of limit.",
        {"resource_limit"},
        {},
    ),
    ("disk", "OSError: [Errno 28] No space left on device: '/tmp/spill/part-0004'", {"resource_limit"}, {}),
    ("postgres timeout", "ERROR: canceling statement due to statement timeout", {"resource_limit"}, {}),
    (
        "python memory",
        "MemoryError: Unable to allocate 3.2 GiB for an array with shape (430000000,)",
        {"resource_limit"},
        {},
    ),
    (
        "python trace",
        'Traceback (most recent call last):\n  File "/srv/jobs/rollup.py", line 41, in <module>\n    main()\nZeroDivisionError: division by zero',
        {"trace"},
        {"line": 41},
    ),
    (
        "java npe",
        "java.lang.NullPointerException\n\tat com.acme.etl.Mapper.apply(Mapper.java:57)\n\tat com.acme.etl.Runner.run(Runner.java:12)",
        {"trace"},
        {"line": 57},
    ),
    (
        "go panic",
        "panic: runtime error: index out of range [3] with length 3\n\ngoroutine 1 [running]:",
        {"trace"},
        {},
    ),
    (
        "deadlock is not a connection",
        "ERROR: deadlock detected. Lock wait timeout exceeded; try restarting transaction",
        set(),
        {},
    ),
    (
        "heartbeat is not a connection",
        "Task instance did not send a heartbeat for 300s and was marked as zombie; timed out",
        set(),
        {},
    ),
    ("plain failure", "Task exited with return code 1", set(), {}),
    ("empty", "", set(), {}),
]


@pytest.mark.parametrize(("label", "text", "categories", "expected"), CASES, ids=[c[0] for c in CASES])
def test_error_text_is_read_by_category_and_detail(
    label: str, text: str, categories: set[str], expected: dict[str, Any]
) -> None:
    reading = read_error(text)
    assert set(reading.categories) == categories
    for key, value in expected.items():
        assert getattr(reading, key) == value, key
