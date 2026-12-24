MISSING_COLUMN = {
    "bigquery": "Unrecognized name: {field} at [{line}:{col}]",
    "postgres": 'ERROR:  column "{field}" does not exist\nLINE {line}: select {field} from {table}',
    "spark": "[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column or function parameter with name `{field}` cannot be resolved. SQLSTATE: 42703; line {line} pos {col}",
    "snowflake": "SQL compilation error: error line {line} at position {col}\ninvalid identifier '{upper_field}'",
    "dbt": 'Database Error in model {model} (models/{model}.sql)\n  column "{field}" does not exist\n  compiled Code at target/run/{model}.sql',
    "python": "KeyError: '{field}'",
    "free": "the transform stopped because the source no longer provides {field}",
}
PERMISSION = {
    "bigquery": "Access Denied: Table {table}: User does not have permission bigquery.tables.getData on table {table} for identity {identity}",
    "postgres": "ERROR:  permission denied for table {table}",
    "snowflake": "SQL access control error: Insufficient privileges to operate on table '{upper_table}'",
    "spark": 'org.apache.hadoop.security.AccessControlException: Permission denied: user={identity}, access=READ, inode="/warehouse/{table}"',
    "http": "HTTP 403 Forbidden: caller {identity} lacks {perm}",
    "free": "the service account {identity} is no longer allowed to read {table}",
}
CONNECTION = {
    "postgres": 'psycopg2.OperationalError: connection to server at "{host}", port 5432 failed: Connection refused',
    "java": "java.net.SocketTimeoutException: connect timed out while opening {host}:443",
    "python": "requests.exceptions.ConnectionError: HTTPSConnectionPool(host='{host}', port=443): Max retries exceeded (Caused by NewConnectionError: [Errno 111] Connection refused)",
    "dns": "getaddrinfo ENOTFOUND {host}",
    "free": "could not reach {host} from the worker network",
}
MEMORY = {
    "spark": "Container killed by YARN for exceeding memory limits. 2.1 GB of 2 GB physical memory used. Consider boosting spark.executor.memoryOverhead.",
    "java": "java.lang.OutOfMemoryError: Java heap space",
    "k8s": "OOMKilled: container exceeded its memory limit of {limit}",
    "bigquery": "Resources exceeded during query execution: The query could not be executed in the allotted memory.",
    "free": "the worker ran out of memory at the {limit} limit",
}
QUOTA = {
    "bigquery": "Quota exceeded: Your project exceeded quota for concurrent queries. For more information, see https://cloud.google.com/bigquery/docs/troubleshoot-quotas",
    "gcp": "429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric 'Read requests' and limit 'Read requests per minute' of service '{service}'",
    "java": "com.google.api.gax.rpc.ResourceExhaustedException: io.grpc.StatusRuntimeException: RESOURCE_EXHAUSTED: quota exceeded",
    "free": "the project used up its request allowance for {service}",
}
PROVIDER = {
    "gcp": "503 UNAVAILABLE: The service is currently unavailable.",
    "bigquery": "Error: backendError: Backend Error. Retrying may solve the problem.",
    "http": "HTTP 503 Service Unavailable from {service}",
    "free": "the managed service kept answering that it was temporarily unavailable",
}
RATE_LIMIT = {
    "http": "429 Too Many Requests: rate limit exceeded",
    "python": "HTTPError: 429 Client Error: Too Many Requests for url",
    "free": "the upstream API is throttling requests",
}
DUPLICATE_JOIN = {
    "bigquery": "Resources exceeded: join output exceeded the input rows by a factor of 6: the join key is not unique",
    "dbt": "Failure in test unique_{model}_id (models/schema.yml)\n  Got 512 results, configured to fail if != 0",
    "snowflake": "Duplicate row detected during DML action: join key repeats",
    "free": "the join produced many more rows than its input because the key repeats",
}
INCOMPLETE_INPUT = {
    "airflow": "ExternalTaskSensor timed out: input partition count {arrived} of {expected}",
    "python": "ValueError: input batch incomplete: {arrived} of {expected} partitions",
    "free": "only {arrived} of the {expected} input partitions had landed when the step ran",
}
STACK = {
    "python": 'Traceback (most recent call last):\n  File "/app/transforms/{model}.py", line {line}, in transform\n    frame = frame.astype(schema)\nTypeError: Cannot cast DatetimeArray to dtype float64',
    "java": 'java.lang.NullPointerException: Cannot invoke "String.length()" because "value" is null\n\tat com.acme.etl.Normalise.apply(Normalise.java:{line})\n\tat com.acme.etl.Job.run(Job.java:88)',
    "spark": "org.apache.spark.SparkException: Job aborted due to stage failure: Task 3 in stage 7.0 failed 4 times, most recent failure: java.lang.ClassCastException: class java.lang.Long cannot be cast to class java.lang.Integer",
    "free": "the new library version raises an exception when it converts the timestamp column",
}
UNKNOWN = {
    "encoding": "UnicodeDecodeError: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte",
    "deadlock": "ERROR:  deadlock detected\nDETAIL:  Process 4121 waits for ShareLock on transaction 99812; blocked by process 4188.",
    "zombie": "Detected zombie job: task instance heartbeat stopped; marking task as failed",
    "partition_gap": "partition filter matched no partitions for the requested day; zero rows written",
}
