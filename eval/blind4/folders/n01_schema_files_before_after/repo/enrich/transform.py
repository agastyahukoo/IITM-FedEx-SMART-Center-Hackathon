def enrich(row):
    return {
        "event_id": row["event_id"],
        "visitor": row["visitor_ref"],
    }
