def enrich(rows):
    out = []
    for row in rows:
        name = row["name"].strip()
        # address moved
        city = row["address"]["city"]
        out.append((name, city))
    return out
