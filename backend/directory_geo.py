"""Representative points for agency line features, never access points."""
import math


def representative_point(feature, bounds):
    """Use the middle vertex of the longest vertex-count path, in WGS84.

    Retains the point selection used during the initial directory import.
    Return None for invalid or out-of-region geometry; do not invent a point.
    """
    paths = (feature.get('geometry') or {}).get('paths') or []
    paths = [p for p in paths if isinstance(p, list) and p]
    if not paths:
        return None
    path = max(paths, key=len)
    try:
        lon, lat = path[len(path) // 2][:2]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   and math.isfinite(v) for v in (lon, lat)):
            return None
        west, south, east, north = bounds
        if not (west <= lon <= east and south <= lat <= north):
            return None
        return lon, lat, len(path)
    except (TypeError, ValueError, IndexError):
        return None
