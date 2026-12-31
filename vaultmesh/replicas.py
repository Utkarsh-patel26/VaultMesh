"""Placement decisions for a single immutable piece, with no I/O."""


def _rank(stores, candidates):
    def score(name):
        info = stores[name]
        return (-info["speed"] / (1 + max(0, info["errors"])) ** 2, name)
    return sorted((n for n in candidates if n in stores and stores[n].get("online", True)), key=score)


def read(stores, copies, bad=()):
    """Return eligible verified locations in retry order."""
    return _rank(stores, set(copies) - set(bad))


def write(stores, copies, size, count, avoid=()):
    """Return additional destinations, preferring independent failure domains."""
    if size < 0 or count < 1:
        raise ValueError("Choose a nonnegative size and positive replica count")
    present = set(copies)
    domains = {stores[n].get("domain", n) for n in present if n in stores}
    choices = _rank(stores, stores.keys() - present - set(avoid))
    choices = [n for n in choices if stores[n].get("writable", True)
               and stores[n]["free"] - stores[n].get("reserve", 0) >= size]
    selected = []
    while choices and len(selected) + len(present) < count:
        name = next((n for n in choices if stores[n].get("domain", n) not in domains), choices[0])
        selected.append(name)
        domains.add(stores[name].get("domain", name))
        choices.remove(name)
    return selected


def repair(stores, copies, size, count, bad=(), retiring=()):
    """Replan after every verified copy. Never retire the last known source."""
    copies, bad, retiring = set(copies), set(bad), set(retiring)
    sources = read(stores, copies, bad)
    retained = set(sources) - retiring
    destinations = write(stores, retained, size, count, retiring | bad) if sources else []
    return dict(sources=sources, destinations=destinations,
                shortfall=max(0, count - len(retained) - len(destinations)),
                can_retire=sorted(copies & retiring) if len(retained) >= count and count > 0 else [])


def migrate(stores, copies, size, count, retiring):
    return repair(stores, copies, size, count, retiring=retiring)
