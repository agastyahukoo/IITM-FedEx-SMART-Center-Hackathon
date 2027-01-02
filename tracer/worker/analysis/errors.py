import re
from dataclasses import dataclass, field
from functools import lru_cache

IDENT = r"[`'\"\[]{0,2}([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*)[`'\"\]]{0,2}"
TABLE = r"[`'\"\[]?([A-Za-z_][A-Za-z0-9_$\-]*(?::[A-Za-z0-9_\-]+)?(?:\.[A-Za-z_][A-Za-z0-9_$\-]*)*)[`'\"\]]?"
NAME_IN_ERROR = (
    re.compile(rf"(?i)\bunrecognized name:?\s*{IDENT}"),
    re.compile(rf"(?i)\bname {IDENT} not found inside\b"),
    re.compile(rf"(?i)\bfield name {IDENT} does not exist\b"),
    re.compile(
        rf"(?i)\b(?:column|field|attribute|property) {IDENT} (?:does not exist|(?:was |is )?not found|cannot be resolved|is missing)"
    ),
    re.compile(rf"(?i)\bcolumn or function parameter with name {IDENT} cannot be resolved"),
    re.compile(rf"(?i)\bcannot resolve {IDENT} given input columns"),
    re.compile(rf"(?i)\binvalid identifier {IDENT}"),
    re.compile(rf"(?i)\bunknown column {IDENT}"),
    re.compile(rf"(?i)\binvalid column name {IDENT}"),
    re.compile(rf"(?i)\bno such column:?\s*{IDENT}"),
    re.compile(rf"(?i)\bno field named {IDENT}"),
    re.compile(rf"(?i)\bno such (?:struct )?field:?\s*{IDENT}"),
    re.compile(rf"(?i)\bmissing (?:required )?(?:column|field) {IDENT}"),
    re.compile(rf"(?i)\b(?:column|field) {IDENT} (?:was|has been) (?:removed|dropped|renamed)"),
    re.compile(
        rf"(?i)\bthe {IDENT} (?:column|field) (?:is missing|no longer exists|was removed|was dropped)"
    ),
    re.compile(r"(?i)\bKeyError:\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]"),
    re.compile(r"(?i)\[['\"]([A-Za-z_][A-Za-z0-9_]*)['\"](?:,[^\]]*)?\] not in index"),
)
TABLE_IN_ERROR = (
    re.compile(rf"(?i)\b(?:relation|table|object|view) {TABLE} (?:does not exist|not found|was not found)"),
    re.compile(rf"(?i)\bnot found:\s*table\s+{TABLE}"),
    re.compile(rf"(?i)\bpermission denied for (?:table|relation|schema|view|sequence) {TABLE}"),
    re.compile(
        rf"(?i)\binsufficient privileges to operate on (?:table|schema|view|warehouse|database) {TABLE}"
    ),
    re.compile(rf"(?i)\baccess denied:? (?:table|dataset|view) {TABLE}"),
    re.compile(rf"(?i)\baccess to {TABLE} is (?:not allowed|prohibited|forbidden|denied)"),
    re.compile(rf"(?i)\bon (?:table|dataset|bucket|resource|project|relation) {TABLE}"),
    re.compile(rf"(?i)\b(?:allowed|permitted|authori[sz]ed) to (?:read|write|query|access) {TABLE}"),
    re.compile(rf"(?i)\bmay not (?:read|write|query|access) (?:from |to |the )*(?:table |dataset )?{TABLE}"),
)
OBJECT = r"['\"`]?([a-z0-9][\w.\-]*[a-z0-9])"
OBJECT_IN_ERROR = (
    re.compile(rf"(?i)\bgs://{OBJECT}"),
    re.compile(rf"(?i)\bstorage\.googleapis\.com/(?:(?:upload/)?storage/v1/b/)?{OBJECT}"),
    re.compile(rf"(?i)\bprojects/[\w\-]+/(?:topics|subscriptions|secrets)/{OBJECT}"),
    re.compile(rf"(?i)\b(?:bucket|topic|subscription|secret)[:=]?\s+(?:named\s+)?{OBJECT}"),
)
NOT_AN_OBJECT = frozenset(
    ["is", "was", "does", "not", "has", "and", "or", "the", "in", "for", "with", "storage", "upload"]
    + ["policy", "policies", "access", "cannot", "denied", "value", "version", "manager", "name", "by"]
)
PERMISSION = (
    re.compile(r"\baccessDenied\b"),
    re.compile(r"(?i)\blacks? (?:the )?(?:required )?(?:permissions?|roles?/?|access)\b"),
    re.compile(r"(?i)\bpermission[_ ]?denied(?:error|exception)?\b"),
    re.compile(r"(?i)\bmay not (?:read|write|query|access|use|call|list|modify|delete)\b"),
    re.compile(r"(?i)\bpermission\s+['\"`]?[a-z][\w.]*['\"`]?\s+(?:denied|is required|missing)"),
    re.compile(r"(?i)\baccess[ _]denied\b"),
    re.compile(r"(?i)\b(?:403|401)\b(?:\s+|:\s*)(?:forbidden|unauthori[sz]ed|client error)"),
    re.compile(r"(?i)\b(?:status(?:_code)?|http(?:/\d(?:\.\d)?)?)[=: ]+(?:401|403)\b"),
    re.compile(r"(?i)\bforbidden\b"),
    re.compile(r"(?i)\bunauthori[sz]ed\b"),
    re.compile(
        r"(?i)\bdoes not have (?:the )?(?:permission|access|privilege|[a-z]+\.[a-z]+\.[a-zA-Z]+ (?:access|permission))"
    ),
    re.compile(r"(?i)\binsufficient (?:privileges|permissions|scopes)\b"),
    re.compile(r"(?i)\bnot authori[sz]ed\b"),
    re.compile(r"(?i)\bmust be owner of\b"),
    re.compile(r"(?i)\bpassword authentication failed\b"),
    re.compile(r"(?i)\b(?:AccessControlException|AccessDeniedException|PermissionError|SecurityException)\b"),
    re.compile(r"(?i)\bcannot (?:get|list|watch|create|update|patch|delete) resource\b"),
    re.compile(r"(?i)\baccess (?:to \S+ )?is (?:not allowed|prohibited|forbidden)\b"),
    re.compile(r"(?i)\boperation not permitted\b"),
    re.compile(
        r"(?i)\b(?:no longer|not) (?:allowed|permitted|authori[sz]ed) to (?:read|write|query|access|use|call)\b"
    ),
    re.compile(r"(?i)\b(?:lost|lacks|revoked) (?:its |the )?(?:access|grant|role|permission)\b"),
    re.compile(r"(?i)\b(?:invalid|expired|revoked) (?:credentials?|token|grant)\b"),
)
IDENTITY = (
    re.compile(r"\b([a-z][a-z0-9-]*@[a-z][a-z0-9-]*\.iam\.gserviceaccount\.com)\b"),
    re.compile(r"\b(system:serviceaccount:[a-z0-9-]+:[a-z0-9-]+)\b"),
    re.compile(r"(?i)\buser=([A-Za-z0-9_.\-@]+)"),
    re.compile(
        r"(?i)\bfor (?:user|role|identity|principal|service account)\s+['\"`]?([A-Za-z0-9_.\-@]*[A-Za-z0-9])"
    ),
    re.compile(
        r"(?i)\b(?:user|role|identity|principal|account|caller)\s*[:=]?\s*['\"`]([A-Za-z0-9_.\-@:]*[A-Za-z0-9])['\"`]"
    ),
    re.compile(
        r"(?i)\b(?:identity|principal|caller|service account)\s*[:=]?\s*([A-Za-z0-9_.\-@]*[A-Za-z0-9])"
    ),
    re.compile(
        r"(?i)\b([A-Za-z0-9_.\-@]*[A-Za-z0-9])\s+(?:lacks|does not have|is not (?:authori[sz]ed|allowed|permitted)|may not)\b"
    ),
)
NOT_AN_IDENTITY = {
    "identity",
    "principal",
    "account",
    "caller",
    "the",
    "this",
    "that",
    "access",
    "table",
    "user",
    "it",
    "you",
    "caller does",
    "request",
    "role",
}
PERMISSION_NAME = (
    re.compile(r"(?i)\bpermissions?\s+['\"`]?([a-z][a-zA-Z0-9]*(?:\.[a-zA-Z0-9]+){1,3})['\"`]?"),
    re.compile(
        r"(?i)\bdoes not have\s+['\"`]?([a-z][a-zA-Z0-9]*(?:\.[a-zA-Z0-9]+){1,3})['\"`]?\s+(?:access|permission)"
    ),
    re.compile(
        r"(?i)\b(?:requires?|missing)\s+(?:the\s+)?(?:permission|role)\s+['\"`]?([A-Za-z][A-Za-z0-9_./]+)"
    ),
    re.compile(
        r"(?<![@.\w-])((?:bigquery|storage|pubsub|dataflow|dataproc|secretmanager|composer|cloudsql|iam|run|spanner)(?:\.[a-zA-Z]+){2})\b"
    ),
    re.compile(r"(?i)\baccess=([A-Z_]+)"),
    re.compile(r"(?i)\b(cannot (?:get|list|watch|create|update|patch|delete) resource \"?[a-z]+\"?)"),
    re.compile(r"(?i)\b(?:privilege|grant)\s+['\"`]?([A-Z][A-Z ]*[A-Z])['\"`]?\s+(?:on|is required)"),
)
CONNECTION = (
    re.compile(
        r"(?i)\b(?:server|remote host|peer) (?:unexpectedly )?closed the connection\b|\bSSL SYSCALL error\b"
    ),
    re.compile(
        r"(?i)\blost connection to\b|\bcommunications? link failure\b|\bbroker (?:transport failure|not available)\b|\bNoBrokersAvailable\b"
    ),
    re.compile(r"(?i)\bconnection to \S+ timed out\b|\bConnect(?:ion)?TimeoutError\b"),
    re.compile(r"(?i)\bconnection (?:refused|reset|closed unexpectedly|timed out|aborted)\b"),
    re.compile(r"(?i)\b(?:ECONNREFUSED|ECONNRESET|ETIMEDOUT|EHOSTUNREACH|ENETUNREACH|ENOTFOUND|EAI_AGAIN)\b"),
    re.compile(r"(?i)\bcould not (?:connect to server|translate host name|establish (?:a )?connection)\b"),
    re.compile(
        r"(?i)\b(?:name or service not known|temporary failure in name resolution|name resolution failed|nodename nor servname)\b"
    ),
    re.compile(r"(?i)\b(?:no route to host|network is unreachable|host is unreachable|broken pipe)\b"),
    re.compile(
        r"(?i)\b(?:UnknownHostException|ConnectException|SocketTimeoutException|NoRouteToHostException|ConnectTimeoutException|CommunicationsException)\b"
    ),
    re.compile(
        r"(?i)\b(?:ConnectionError|ConnectTimeout|NewConnectionError|MaxRetryError|ServiceUnavailable: 503 (?:failed to connect|connection))\b"
    ),
    re.compile(r"(?i)\bupstream connect error\b"),
    re.compile(r"(?i)\bno such host\b|\bdial (?:tcp|udp)\b|\bgetaddrinfo\b|\bcould not resolve host\b"),
    re.compile(r"(?i)\b(?:dns|NXDOMAIN)\b.{0,40}\b(?:fail|error|not found|lookup)"),
    re.compile(r"(?i)\b(?:failed to|unable to) (?:connect|resolve|reach)\b"),
    re.compile(r"(?i)\b(?:connect|socket|handshake|i/o) time(?:d)? ?out\b"),
    re.compile(r"(?i)\b(?:tls|ssl) handshake (?:failed|error|timeout)\b"),
)
NOT_CONNECTION = re.compile(
    r"(?i)\b(?:lock wait timeout|statement timeout|deadlock|query timeout|execution time ?out|heartbeat)\b"
)
HOST = (
    re.compile(r"(?i)\bhost(?: name)?\s+['\"`]([A-Za-z0-9_.\-]+)['\"`]"),
    re.compile(r"(?i)\b(?:ENOTFOUND|EAI_AGAIN|UnknownHostException:?)\s+([A-Za-z0-9_.\-]+)"),
    re.compile(r"(?i)\bhost=['\"]?([A-Za-z0-9_.\-]+)"),
    re.compile(
        r"(?i)\b(?:to|connect to|reach|resolve)\s+([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)(?::(\d{2,5}))?"
    ),
    re.compile(r"(?i)\b([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+):(\d{2,5})\b"),
)
RESOURCE_LIMIT = (
    re.compile(
        r"(?i)\bmemory limit of [\d.]+ ?\w+ exceeded\b|\bexceeded (?:its |the )?(?:query )?resource limits?\b"
    ),
    re.compile(
        r"(?i)\btoo many (?:connections|clients)\b|\bremaining connection slots are reserved\b|\bconnection pool (?:is )?exhausted\b"
    ),
    re.compile(r"\bRESOURCE_POOL_EXHAUSTED\b|(?i:\bdoes not have enough resources\b)"),
    re.compile(r"(?i)\bout of memory\b"),
    re.compile(r"(?i)\bOutOfMemoryError\b"),
    re.compile(r"(?i)\bMemoryError\b"),
    re.compile(r"(?i)\bOOM ?Killed\b|\boom-kill\b|\bOOM\b"),
    re.compile(r"(?i)\bexit(?:ed with)? code:? 137\b"),
    re.compile(r"(?i)\bGC overhead limit exceeded\b"),
    re.compile(r"(?i)\bexceeding (?:physical |virtual )?memory limits?\b"),
    re.compile(r"(?i)\bmemory limit(?:s)? (?:exceeded|reached)\b"),
    re.compile(r"(?i)\bresources exceeded during query execution\b"),
    re.compile(r"(?i)\bcould not be executed in the allotted memory\b"),
    re.compile(r"(?i)\bno space left on device\b|\bdisk (?:is )?full\b|\bdisk quota exceeded\b"),
    re.compile(r"(?i)\bcould not (?:resize|extend|write to) (?:shared memory|file)\b"),
    re.compile(r"(?i)\bcanceling statement due to statement timeout\b|\bstatement timeout\b"),
    re.compile(
        r"(?i)\b(?:spill(?:ed)? to (?:local )?disk|exceeded (?:the )?(?:maximum|max) (?:memory|execution time))\b"
    ),
    re.compile(r"(?i)\bcpu limit\b|\bcpu (?:throttl|quota exceeded)"),
    re.compile(r"(?i)\bkilled\b.{0,40}\bmemory\b|\bmemory\b.{0,40}\bkilled\b"),
)
LIMIT_VALUE = (
    re.compile(r"(?i)\bof (\d+(?:\.\d+)?\s?(?:[KMGT]i?B|bytes))\b"),
    re.compile(
        r"(?i)\blimit(?: of|:|=| is)?\s+(\d+(?:\.\d+)?\s?(?:[KMGT]i?B?|bytes|ms|s|seconds|minutes|%))"
    ),
    re.compile(r"(?i)\b(\d+(?:\.\d+)?\s?(?:[KMGT]i?B|bytes)) (?:limit|exceeded|max)"),
    re.compile(r"(?i)\b(Java heap space|Metaspace|direct buffer memory)\b"),
)
TRACE = (
    re.compile(
        r"\b(?:ClassNotFoundException|UnsupportedClassVersionError|VersionConflict|DistributionNotFound)\b|\bBroken DAG\b"
    ),
    re.compile(r"\bTraceback \(most recent call last\)"),
    re.compile(r"\bFile \"[^\"]+\", line \d+"),
    re.compile(r"\n\s+at [\w$.]+\([\w$]+\.(?:java|scala|kt):\d+\)"),
    re.compile(r"\bat [\w$.]+\([\w$]+\.(?:java|scala|kt):\d+\)"),
    re.compile(r"\bException in thread \""),
    re.compile(r"\bCaused by: [\w.$]+(?:Exception|Error)\b"),
    re.compile(
        r"\b(?:NullPointerException|ClassCastException|NoSuchMethodError|NoClassDefFoundError|IllegalStateException|IllegalArgumentException|ArrayIndexOutOfBoundsException)\b"
    ),
    re.compile(
        r"\b(?:TypeError|ValueError|AttributeError|IndexError|ZeroDivisionError|ModuleNotFoundError|ImportError|AssertionError|NameError|RecursionError|UnicodeDecodeError):"
    ),
    re.compile(r"\bpanic: |\bgoroutine \d+ \["),
    re.compile(r"(?i)\bsegmentation fault\b|\bSIGSEGV\b|\bcore dumped\b"),
    re.compile(r"(?i)\bstack ?trace\b|\bunhandled exception\b"),
)
CREDENTIAL = (
    re.compile(r"\bUNAUTHENTICATED\b"),
    re.compile(r"(?i)\binvalid (?:authentication|jwt) \w+"),
    re.compile(r"(?i)\binvalid_grant\b|\binvalid_client\b|\binvalid_token\b"),
    re.compile(
        r"(?i)\b(?:invalid|expired|revoked|bad) (?:api key|access key|credentials?|token|secret|password)\b"
    ),
    re.compile(
        r"(?i)\b(?:api key|access key|credentials?|token|secret|password|signature)\b.{0,30}\b(?:expired|revoked|rotated|disabled|not valid|invalid|destroyed)\b"
    ),
    re.compile(r"(?i)\bpassword authentication failed\b|\blogin failed for user\b"),
    re.compile(
        r"(?i)\b(?:RefreshError|DefaultCredentialsError|ExpiredTokenException|InvalidClientTokenId)\b"
    ),
    re.compile(r"(?i)\bsecret version\b.{0,60}\b(?:disabled|destroyed|not found)\b"),
)
CERTIFICATE = (
    re.compile(r"(?i)\bx509\b"),
    re.compile(
        r"(?i)\bcertificate\b.{0,60}\b(?:expired|not yet valid|verify failed|unknown|untrusted|self[- ]signed|mismatch|revoked)\b"
    ),
    re.compile(
        r"\bCERTIFICATE_VERIFY_FAILED\b|\bPKIX path\b|\bSSLCertVerificationError\b|\bCertificateExpiredException\b"
    ),
    re.compile(r"(?i)\bhostname .{0,60} does(?:n't| not) match\b"),
)
QUOTA = (
    re.compile(
        r"(?i)\bquota [\'\"`]?\w+[\'\"`]? (?:has been )?(?:exceeded|exhausted|reached)\b|\bexceeded rate limits\b"
    ),
    re.compile(
        r"(?i)\bquota (?:has been )?(?:exceeded|exhausted|reached)\b|\bexceeded (?:the |its |your )?(?:\w+ ){0,3}quota\b"
    ),
    re.compile(r"\bRESOURCE_EXHAUSTED\b|\b(?:quota|rateLimit)Exceeded\b"),
    re.compile(r"(?i)\binsufficient (?:\w+ )?quota\b|\bquota limit\b"),
)
LOCATION = (
    re.compile(r"(?i)\bin different (?:locations|regions)\b"),
    re.compile(r"(?i)\bwas not found in location\b|\bnot found in (?:region|location)\b"),
    re.compile(r"(?i)\b(?:location|region)\b.{0,30}\b(?:mismatch|does not match|must match|constraint)\b"),
)
TIME_LIMIT = (
    re.compile(r"\b(?:job|query)Timeout\b"),
    re.compile(r"(?i)\bpoll timeout has expired\b|\blonger than the configured max\.poll\.interval\.ms\b"),
    re.compile(r"\bCommitFailedException\b"),
    re.compile(r"(?i)\b(?:operation|query|job|task|step|stage|execution|statement) timed out after\b"),
    re.compile(
        r"(?i)\bexceeded (?:its |the )?(?:maximum )?(?:execution|run|task|job|query)[ _]?(?:timeout|time(?: limit)?)\b"
    ),
    re.compile(r"(?i)\b(?:execution|task|job|query|statement|step) timed? ?out\b|\bstatement timeout\b"),
    re.compile(r"(?i)\bdeadline[_ ]exceeded\b"),
    re.compile(r"\bAirflow(?:Task|Sensor)Timeout\b|\bTimeoutExpired\b"),
    re.compile(r"(?i)\btimeout of \d+"),
    re.compile(r"(?i)\b(?:exceeded|reached|hit|over) (?:the |its |a )?(?:\w+ )?time[- ]?limit\b"),
    re.compile(r"(?i)\btime[- ]?limit\b.{0,40}\b(?:exceeded|reached)\b|\bran (?:out of time|too long)\b"),
)
LOCK = (
    re.compile(r"(?i)\bdeadlock\b"),
    re.compile(
        r"(?i)\block (?:wait )?timeout\b|\bcould not obtain lock\b|\bwaits? for \w*lock\b|\bdatabase is locked\b"
    ),
    re.compile(r"(?i)\bcould not serialize access\b|\bserialization failure\b"),
    re.compile(
        r"(?i)\bconcurrent (?:update|append|write|transaction|modification)s?\b|\bConcurrentAppendException\b"
    ),
)
WORKER_LOST = (
    re.compile(r"(?i)\bSIGKILL\b|\bSparkContext was shut down\b|\bCrashLoopBackOff\b"),
    re.compile(
        r"(?i)\bzombie\b|\b(?:no|missed|lost) heartbeat\b|\bheartbeat (?:timeout|timed out|lost|missed)\b"
    ),
    re.compile(r"(?i)\breceived SIGTERM\b|\bSIGTERM\b|\bexit(?:ed with)? code:? 143\b"),
    re.compile(
        r"(?i)\b(?:worker|executor|node|pod|instance|vm)\b.{0,40}\b(?:lost|preempted|evicted|terminated|disappeared|unreachable|shut ?down)\b"
    ),
    re.compile(r"\bWorkerLostError\b|\bExecutorLostFailure\b|\bPreempted\b|\bEvicted\b"),
)
MISSING_OBJECT = (
    re.compile(r"\b(?:notFound|ImagePullBackOff|ErrImagePull)\b"),
    re.compile(
        r"(?i)\b(?:table|view|dataset|bucket|topic|subscription|queue|secret)(?: or view)? (?:does not exist|not found)\b"
    ),
    re.compile(r"(?i)\bno such (?:object|key|file|bucket|table|topic|subscription|dataset)\b"),
    re.compile(
        r"\bNoSuch(?:Key|Bucket|Table|File)(?:Error|Exception)?\b|\bFileNotFoundError\b|\bFileNotFoundException\b"
    ),
    re.compile(r"(?i)\bnot found:? (?:table|dataset|bucket|object|file|topic|subscription|job|model|view)\b"),
    re.compile(
        rf"(?i)\b(?:relation|table|view|dataset|bucket|object|topic|subscription|path|file) {TABLE} (?:does not exist|(?:was |is )?not found)"
    ),
    re.compile(r"(?i)\b(?:path|file|object|blob) (?:does not exist|not found)\b"),
    re.compile(
        r"(?i)\b(?:gs|s3a?|abfss?|hdfs|wasbs?|file)://\S+ (?:does not exist|(?:was |is )?(?:not found|missing))"
    ),
    re.compile(r"(?i)\bnot found:? (?:gs|s3a?|abfss?|hdfs)://"),
)
VALUE = (
    re.compile(r"(?i)\bparsing error in row\b|\bfield overflow\b|\bvalue too long for\b|\bout of bounds\b"),
    re.compile(
        r"(?i)\b(?:could not|cannot|can't|failed to|unable to) (?:parse|decode|convert|deserialize)\b"
    ),
    re.compile(
        r"(?i)\binvalid (?:input syntax|date|timestamp|datetime|time|number|numeric|value|literal|json|character|utf-?8|format)\b"
    ),
    re.compile(r"(?i)\bbad (?:int64|double|float|numeric|bool|date|timestamp|string|character) value\b"),
    re.compile(
        r"(?i)\bdoes not match format\b|\bout of range (?:for|value)\b|\bvalue out of range\b|\bfailed to parse\b"
    ),
    re.compile(
        r"\bJSONDecodeError\b|\bUnicodeDecodeError\b|\bDateTimeParseException\b|\bNumberFormatException\b|\bJsonParseException\b"
    ),
    re.compile(
        r"(?i)\btoo many (?:columns|fields|values)\b|\bmissing (?:close )?(?:quote|delimiter)\b|\bCSV (?:table )?(?:encountered|processing)\b"
    ),
)
TYPE = (
    re.compile(
        r"(?i)\bincompatible schema\b|\bAvroTypeException\b|\bcannot add fields\b|\bfound \w+, expecting \w+"
    ),
    re.compile(r"(?i)\bno matching signature\b"),
    re.compile(r"(?i)\boperator does not exist\b"),
    re.compile(r"(?i)\b(?:type|datatype|data type) mismatch\b|\bincompatible (?:data )?types?\b"),
    re.compile(
        r"(?i)\bhas (?:changed )?type \w+\b.{0,40}\b(?:which cannot|but|to)\b|\bcannot be (?:cast|coerced|assigned)\b"
    ),
    re.compile(
        r"(?i)\bchanged type from\b|\bexpected (?:type )?\w+,? (?:but )?(?:got|found|received)(?: type)? \w+"
    ),
)
SHAPE = (
    re.compile(
        r"(?i)\bschema (?:does not|doesn't|did not) match\b|\bschema (?:mismatch|update)\b.{0,40}\b(?:detected|table|add)\b"
    ),
    re.compile(
        r"(?i)\bcannot add (?:required )?(?:fields|columns)\b|\bincompatible with an earlier schema\b"
    ),
    re.compile(r"(?i)\bfield \S+ has changed (?:type|mode) from\b"),
    re.compile(
        r"(?i)\b(?:column count|number of columns) .{0,60}\b(?:does not|not) match\b|\btoo many columns\b"
    ),
    re.compile(r"(?i)\breferences column position \d+, but line contains only\b"),
    re.compile(r"(?i)\b(?:wrong|different|unequal|mismatched) (?:column count|number of columns)\b"),
    re.compile(r"(?i)\binsert has (?:more|fewer) (?:expressions|target columns)\b"),
    re.compile(r"(?i)\bparquet column '\S+' has type \w+ which does not match\b"),
)
NULL = (
    re.compile(r"(?i)\bmissing required (?:field|column|value)\b|\bis either missing or null\b"),
    re.compile(r"(?i)\bviolates not-?null constraint\b|\bnull value in column\b"),
    re.compile(r"(?i)\bnot[ -]null constraint failed\b"),
    re.compile(r"(?i)\b(?:column|field|value) .{0,40}\b(?:cannot|can not|must not|may not) be null\b"),
    re.compile(
        r"(?i)\brequired field .{0,40}\b(?:null|missing)\b|\bnull (?:value )?(?:result )?in (?:a )?(?:non-?nullable|required)\b"
    ),
    re.compile(r"(?i)\bonly optional fields can be set to null\b"),
)
DUPLICATE = (
    re.compile(r"(?i)\bmust match at most one source row\b"),
    re.compile(
        r"(?i)\bduplicate (?:key|entry|row|record)s?\b|\bviolates unique constraint\b|\bunique constraint failed\b"
    ),
    re.compile(r"(?i)\bmore than one row returned\b|\bscalar subquery produced more than one\b"),
)
MALFORMED = (
    re.compile(
        r"(?i)\bsyntax error\b|\bparse ?exception\b|\bmismatched input\b|\bunexpected keyword\b|\bexpected end of (?:input|statement)\b"
    ),
    re.compile(
        r"(?i)\b(?:compilation error|template(?:syntax)?error|undefined (?:macro|function)|function not found)\b"
    ),
)
QUERY = (
    re.compile(r"(?i)\bnot allowed in (?:the )?(?:where|group by|order by|having|from|select)\b"),
    *MALFORMED,
    re.compile(r"(?i)\bdivi(?:sion|de) by zero\b"),
    re.compile(r"(?i)\b(?:numeric|integer|int64|arithmetic) overflow\b"),
    re.compile(
        r"(?i)\b(?:neither grouped nor aggregated|must appear in the group by|ambiguous (?:column|name)|column .{0,40} is ambiguous)\b"
    ),
)
REJECTED_REQUEST = (
    re.compile(
        r"(?i)\b(?:400|404|405|406|409|410|415|422|426)\b[:\s-]*(?:client error|bad request|not found|method not allowed|gone|conflict|unprocessable|upgrade required)"
    ),
    re.compile(
        r"(?i)\b(?:status(?:_code)?|http(?:/\d(?:\.\d)?)?)[=: ]+(?:400|404|405|406|409|410|415|422|426)\b"
    ),
    re.compile(
        r"(?i)\b(?:api|endpoint|version|method)\b.{0,60}\b(?:retired|deprecated|removed|sunset|no longer (?:supported|available)|decommissioned)\b"
    ),
)
THROTTLED = (
    re.compile(r"\bThrottlingException\b|(?i:\brate exceeded\b)"),
    re.compile(r"(?i)\b429\b[:\s-]*(?:(?:client|server) error|too many requests|rate)|\btoo many requests\b"),
    re.compile(r"(?i)\b(?:http ?error|status(?:[_ ]code)?|http(?:/\d(?:\.\d)?)?)[=: ]+429\b"),
    re.compile(r"(?i)\brequest (?:rate|limit) (?:is |was )?(?:above|over|exceed(?:s|ed)|reached)\b"),
    re.compile(r"(?i)\brate[ -]?limit(?:ed|ing)?\b|\bthrottl(?:ed|ing)\b"),
)
UNAVAILABLE = (
    re.compile(r"\bUNAVAILABLE\b|\bcode = Unavailable\b|\bservice is currently unavailable\b"),
    re.compile(
        r"\b(?:(?:job)?[bB]ackendError|(?:job)?[iI]nternalError)\b|(?i:\ban internal error occurred\b)"
    ),
    re.compile(
        r"(?i)\b(?:500|502|503|504)\b[:\s-]*(?:server error|internal server error|bad gateway|service unavailable|gateway time)"
    ),
    re.compile(r"(?i)\b(?:status(?:_code)?|http(?:/\d(?:\.\d)?)?)[=: ]+(?:500|502|503|504)\b"),
    re.compile(r"\b50[234] [A-Z][a-z]+"),
    re.compile(r"\b(?:ServiceUnavailable|InternalServerError|BadGateway|GatewayTimeout)\b"),
    re.compile(r"(?i)\b(?:upstream|service|api|source|backend) (?:is |was )?(?:temporarily )?unavailable\b"),
)
SQL_LINE = (
    re.compile(r"\bat \[(\d+):(\d+)\]"),
    re.compile(r"(?i)\bLINE (\d+):"),
    re.compile(r"(?i)\berror line (\d+) at position (\d+)"),
    re.compile(r"(?i)\bline (\d+),? (?:pos|position|col(?:umn)?) (\d+)"),
    re.compile(r"(?i)\bat line (\d+)(?:,? column (\d+))?"),
    re.compile(r"\bFile \"[^\"]+\", line (\d+)"),
    re.compile(r"\([\w$]+\.(?:java|scala|kt):(\d+)\)"),
)


READ_TIMEOUT = re.compile(r"(?i)\bread(?: operation)? timed? ?out\b|\bReadTimeout(?:Error|Exception)?\b")
AROUND_A_TIMEOUT = re.compile(r"\b(?:SocketTimeoutException|MaxRetryError|ConnectionError)\b")

UNANSWERED = (
    re.compile(
        r"(?i)\btimed out (?:while |when )?(?:waiting (?:for|on)|calling|reading from)"
        r" (?:\w[\w.\-]* ){0,5}?(?:service|server|api|host|endpoint|gateway|response|reply)\b"
    ),
    re.compile(r"(?i)\brequest\b[^.;\n]{0,60}\btimed out\b"),
    re.compile(r"(?i)\bno (?:response|reply|answer) (?:from|within|was received|received)\b"),
    re.compile(r"(?i)\b(?:did not|didn['’]t|has not|never) (?:respond|responded|reply|replied)\b"),
    READ_TIMEOUT,
)


PROGRAM_FAULT = (
    re.compile(
        r"\b(?:AttributeError|TypeError|NameError|UnboundLocalError|KeyError|IndexError|ImportError|ModuleNotFoundError"
        r"|RecursionError|NullPointerException|NullReferenceException|ClassCastException|ClassNotFoundException"
        r"|NoClassDefFoundError|NoSuchMethodError|NoSuchFieldError|AbstractMethodError|UnsatisfiedLinkError"
        r"|UnsupportedClassVersionError|(?:Array|String)?IndexOutOfBoundsException|StackOverflowError|ReferenceError"
        r"|VersionConflict|DistributionNotFound)\b"
    ),
    re.compile(r"\bhas no attribute '|\bobject is not (?:callable|subscriptable|iterable)\b"),
    re.compile(r"\bCannot read propert(?:y|ies) of (?:undefined|null)\b|\bis not a function\b"),
    re.compile(
        r"(?i)\bsegmentation fault\b|\bnil pointer dereference\b|\bindex out of range\b|\bBroken DAG\b"
    ),
)
SYMPTOMS: dict[str, tuple[re.Pattern[str], ...]] = {
    "credential": CREDENTIAL,
    "certificate": CERTIFICATE,
    "quota": QUOTA,
    "location": LOCATION,
    "time_limit": TIME_LIMIT,
    "lock": LOCK,
    "worker_lost": WORKER_LOST,
    "missing_object": MISSING_OBJECT,
    "value": VALUE,
    "type": TYPE,
    "shape": SHAPE,
    "null": NULL,
    "duplicate": DUPLICATE,
    "query": QUERY,
    "malformed": MALFORMED,
    "rejected_request": REJECTED_REQUEST,
    "throttled": THROTTLED,
    "unavailable": UNAVAILABLE,
    "unanswered": UNANSWERED,
    "program": PROGRAM_FAULT,
}
TRACE_FILE = (
    re.compile(r"\bFile \"([^\"]+)\", line \d+"),
    re.compile(r"\(([\w$]+\.(?:java|scala|kt)):\d+\)"),
    re.compile(r"\b([\w./\-]+\.(?:py|sql|js|ts|go|rb)):\d+\b"),
)
PLACEHOLDER = re.compile(r"\[FLAGGED-TEXT-\d+\]")
FRAME = re.compile(r"^\s*(?:at [\w$.<>]+\(|File \"|Traceback |\^+\s*$|\.\.\. \d+ more)")
QUOTE_LIMIT = 180


EXCEPTION_NAME = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception)\b")


def quote_error(text: str) -> str:
    lines = [line for raw in PLACEHOLDER.sub("", text).splitlines() if (line := " ".join(raw.split()))]
    said = [line for line in lines if not FRAME.match(line)]
    if not said:
        named = EXCEPTION_NAME.search(" ".join(lines))
        said = [" ".join(lines)[named.start() :]] if named else []
    if not said:
        return ""
    if any("Traceback (most recent call last)" in line for line in lines):
        chosen = said[-1]
    else:
        together = " ".join(said[:3])
        chosen = together if len(together) <= QUOTE_LIMIT else said[0]
    if len(chosen) <= QUOTE_LIMIT:
        return chosen
    return chosen[:QUOTE_LIMIT].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


@dataclass(frozen=True)
class ErrorReading:
    categories: frozenset[str] = frozenset()
    names: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()
    identity: str | None = None
    permission: str | None = None
    host: str | None = None
    port: int | None = None
    line: int | None = None
    column: int | None = None
    limit: str | None = None
    file: str | None = None
    evidence: dict[str, str] = field(default_factory=dict)
    symptoms: frozenset[str] = frozenset()
    objects: tuple[str, ...] = ()

    @property
    def signs(self) -> frozenset[str]:
        return self.categories | self.symptoms

    @property
    def familiar(self) -> bool:
        return bool(self.signs - {"trace"})


def first(patterns: tuple[re.Pattern[str], ...], text: str) -> re.Match[str] | None:
    matches = [m for p in patterns if (m := p.search(text))]
    return min(matches, key=lambda m: m.start()) if matches else None


def every(patterns: tuple[re.Pattern[str], ...], text: str) -> list[str]:
    found = sorted(((m.start(), m.group(1)) for p in patterns for m in p.finditer(text)), key=lambda x: x[0])
    return list(dict.fromkeys(value for _, value in found))


def short(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def identity_in(text: str) -> str | None:
    for pattern in IDENTITY:
        for match in pattern.finditer(text):
            if match.group(1).lower() not in NOT_AN_IDENTITY:
                return match.group(1)
    return None


NOT_A_NAME = frozenset(
    [
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "list",
        "name",
        "names",
        "not",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "type",
        "value",
        "was",
        "with",
    ]
)


@lru_cache(maxsize=2048)
def read_error(text: str) -> ErrorReading:
    if not text.strip():
        return ErrorReading()
    categories: set[str] = set()
    evidence: dict[str, str] = {}
    names = tuple(
        dict.fromkeys(
            n for full in every(NAME_IN_ERROR, text) if (n := short(full)).lower() not in NOT_A_NAME
        )
    )
    if names:
        categories.add("name")
    checks = {
        "permission": PERMISSION,
        "resource_limit": RESOURCE_LIMIT,
        "trace": TRACE,
    }
    for category, patterns in checks.items():
        if match := first(patterns, text):
            categories.add(category)
            evidence[category] = match.group(0)
    symptoms: set[str] = set()
    for symptom, patterns in SYMPTOMS.items():
        if match := first(patterns, text):
            symptoms.add(symptom)
            evidence[symptom] = match.group(0)
    if "query" in symptoms and "malformed" not in symptoms and re.search(r"\.(?:py|java|scala|kt)\b", text):
        symptoms.discard("query")
        evidence.pop("query")
    if (match := first(CONNECTION, text)) and not (
        NOT_CONNECTION.search(text)
        and not re.search(r"(?i)refused|resolve|resolution|unreachable|ENOTFOUND", text)
    ):
        categories.add("connection")
        evidence["connection"] = match.group(0)
    if READ_TIMEOUT.search(text) and first(CONNECTION, AROUND_A_TIMEOUT.sub("", text)) is None:
        categories.discard("connection")
        evidence.pop("connection", None)
    if "unanswered" in symptoms and (categories & {"connection"} or symptoms & {"lock", "time_limit"}):
        symptoms.discard("unanswered")
        evidence.pop("unanswered")
    if names:
        evidence["name"] = names[0]
    host = first(HOST, text) if "connection" in categories else None
    position = first(SQL_LINE, text)
    limit = first(LIMIT_VALUE, text) if "resource_limit" in categories else None
    permission = first(PERMISSION_NAME, text) if "permission" in categories else None
    return ErrorReading(
        frozenset(categories),
        names,
        tuple(every(TABLE_IN_ERROR, text)),
        identity_in(text) if "permission" in categories else None,
        permission.group(1) if permission else None,
        host.group(1) if host else None,
        int(host.group(2)) if host and host.lastindex and host.lastindex >= 2 and host.group(2) else None,
        int(position.group(1)) if position else None,
        int(position.group(2))
        if position and position.lastindex and position.lastindex >= 2 and position.group(2)
        else None,
        limit.group(1) if limit else None,
        trace_files[-1] if (trace_files := every(TRACE_FILE, text)) else None,
        evidence,
        frozenset(symptoms),
        tuple(o for o in every(OBJECT_IN_ERROR, text) if o.lower() not in NOT_AN_OBJECT),
    )


def exhausted(error: str) -> str:
    if re.search(r"(?i)no space left|disk|errno 28", error):
        return "disk space"
    if re.search(r"(?i)\bcpu\b|vcore", error):
        return "CPU"
    return "memory" if re.search(r"(?i)memory|heap|oom|\bgc\b|137", error) else "resource"
