"""Налаштування нагадувань про дні народження в organizations.settings['birthdays']."""
DEFAULTS = {"enabled": True, "hour": 7, "days_before": 0}


def parse_settings(raw) -> dict:
    cfg = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = bool(raw.get("enabled", True))
    for key, lo, hi in (("hour", 0, 23), ("days_before", 0, 7)):
        try:
            cfg[key] = max(lo, min(hi, int(raw.get(key, DEFAULTS[key]))))
        except (TypeError, ValueError):
            cfg[key] = DEFAULTS[key]
    return cfg
