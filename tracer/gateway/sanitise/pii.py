import re
import threading
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from presidio_analyzer import AnalyzerEngine
    from presidio_anonymizer import AnonymizerEngine

ENTITY_KINDS = {
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "PERSON": "PERSON",
    "IP_ADDRESS": "IP",
    "CREDIT_CARD": "CARD",
    "US_SSN": "ID",
    "IBAN_CODE": "IBAN",
}
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

SERVICE_ACCOUNT = re.compile(r"(?i)@[a-z0-9.\-]*\bgserviceaccount\.com$")
IDENTIFIER = re.compile(r"^`?[A-Za-z][A-Za-z0-9]*(?:[_.][A-Za-z0-9]+)+`?$")
PHONE = re.compile(r"(?<![\w.])\+\d{1,3}(?:[ \-.]?\(?\d{1,5}\)?){2,5}(?!\w)")
AADHAAR_LABEL = r"(?:aadhaar|aadhar|uidai|uid)"
AADHAAR = re.compile(
    r"(?<![\w.\-])(?<!\d[ ])[2-9]\d{3}([ \-])\d{4}\1\d{4}(?![ \-]?\d)(?!\w)"
    rf"|(?i:(?<![a-z]){AADHAAR_LABEL}(?![a-z])[^0-9\r\n]{{0,24}})(?P<bare>[2-9]\d{{11}})(?!\d)"
)
PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z](?![A-Za-z0-9])")
NAME_SCORE = 0.85

OPERATIONAL_TEXT = """
access account active agent airflow api application attempt auth authentication authorization avro
backend batch beam bigquery bucket cache certificate client cloud cluster column commit composer config
connection connector container consumer contract credential credentials csv cursor dag dashboard data
database dataflow dataproc dataset datastream dbt deadlock deployment destination disk driver error event
executor expired export extract failed failure feature field file firestore flink folder function gateway
grafana grant heartbeat host hostname import index ingest instance invalid job json kafka key kubernetes
lineage load location lock login looker manifest memory message metric mysql network node null operator
oracle orchestrator parquet partition password permission pipeline pod policy postgres postgresql process
producer project prometheus provider proxy publisher pubsub python query queue quota rabbitmq record
redis redshift region release replica replication request resource response retry role row runner
scheduler schema scope secret sensor server service session shuffle sink snapshot snowflake source
spanner spark sql stage storage stream subscriber subscription table tableau task template tenant
terraform thread timeout token topic trigger trino unknown user value vault version volume warehouse
webhook worker workflow zone
array bigint bignumeric binary boolean bytes char date datetime decimal double enum float geography int
integer interval map nullable number numeric repeated smallint string struct text time timestamp tinyint
uuid varbinary varchar
"""
OPERATIONAL_WORDS = frozenset(OPERATIONAL_TEXT.split())


WORD = re.compile(r"[A-Za-z]+")
NAMING = re.compile(
    r"(?i)\b(?:user|name|named|by|from|for|contact|owner|author|customer|client|patient|employee|mr|mrs|ms|dr|to|with|cc"
    r"|approver|reviewer|assignee|assigned|caller|person)\b[\s:=\"']*$"
)


def common_word(value: str, start: int, end: int) -> bool:
    said = value[start:end]
    single = len(WORD.findall(said)) == 1 or re.search(r"\d", said) is not None
    return said.islower() and single and not NAMING.search(value[:start])


def operational(name: str) -> bool:
    words = WORD.findall(name)
    return bool(words) and all(word.lower() in OPERATIONAL_WORDS for word in words)


LOADING = threading.Lock()


def analyzer() -> "AnalyzerEngine":
    with LOADING:
        return loaded_analyzer()


@lru_cache(maxsize=1)
def loaded_analyzer() -> "AnalyzerEngine":
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    provider = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}],
        }
    )
    return AnalyzerEngine(nlp_engine=provider.create_engine(), supported_languages=["en"])


@lru_cache(maxsize=1)
def anonymizer() -> "AnonymizerEngine":
    from presidio_anonymizer import AnonymizerEngine

    factory: Any = AnonymizerEngine
    return cast("AnonymizerEngine", factory())


def mask_pattern_pii(value: str, alias: Callable[[str, str], str]) -> tuple[str, int]:
    count = 0

    def swap(kind: str) -> Callable[[re.Match[str]], str]:
        def replace(match: re.Match[str]) -> str:
            nonlocal count
            if kind == "EMAIL" and SERVICE_ACCOUNT.search(match.group(0)):
                return match.group(0)
            count += 1
            return alias(kind, match.group(0))

        return replace

    def replace_aadhaar(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        number = match["bare"] or match[0]
        return match[0].removesuffix(number) + alias("ID", re.sub(r"\D", "", number))

    value = EMAIL.sub(swap("EMAIL"), value)
    value = AADHAAR.sub(replace_aadhaar, value)
    value = PAN.sub(swap("ID"), value)
    return PHONE.sub(swap("PHONE"), value), count


def mask_free_text_pii(value: str, alias: Callable[[str, str], str]) -> tuple[str, int]:
    results = [
        result
        for result in analyzer().analyze(text=value, language="en", entities=list(ENTITY_KINDS))
        if not SERVICE_ACCOUNT.search(value[result.start : result.end])
        and (
            result.entity_type != "PERSON"
            or (
                result.score >= NAME_SCORE
                and not IDENTIFIER.match(value[result.start : result.end])
                and not operational(value[result.start : result.end])
                and not common_word(value, result.start, result.end)
            )
        )
    ]
    if not results:
        return value, 0
    from presidio_anonymizer.entities import OperatorConfig

    operators = {
        entity: OperatorConfig("custom", {"lambda": lambda original, kind=kind: alias(kind, original)})
        for entity, kind in ENTITY_KINDS.items()
    }
    masked = anonymizer().anonymize(text=value, analyzer_results=cast(Any, results), operators=operators)
    return masked.text, len(results)
