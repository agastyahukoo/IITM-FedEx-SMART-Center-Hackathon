from ulid import ULID


def new_ulid() -> str:
    return str(ULID())


def new_incident_id() -> str:
    return f"INC-{new_ulid()}"


def new_run_id() -> str:
    return f"run_{new_ulid()}"


def new_handle() -> str:
    return f"rh_{new_ulid()}"


def new_attempt_id() -> str:
    return f"att_{new_ulid()}"


def new_hold_id() -> str:
    return f"hold_{new_ulid()}"
