"""Approximate ZIP centroids for FBSJ's service area (Burlington, Camden,
Gloucester, Salem counties). Good to a mile or two, which is all the distance
score needs. Add ZIPs here as real agency data arrives."""

from __future__ import annotations

import math

ZIP_CENTROIDS: dict[str, tuple[float, float]] = {
    # Camden County
    "08002": (39.930, -75.025),  # Cherry Hill
    "08003": (39.885, -74.970),  # Cherry Hill
    "08009": (39.790, -74.930),  # Berlin
    "08012": (39.785, -75.055),  # Blackwood
    "08021": (39.805, -74.985),  # Clementon / Lindenwold
    "08030": (39.890, -75.115),  # Gloucester City
    "08033": (39.895, -75.035),  # Haddonfield
    "08034": (39.910, -74.995),  # Cherry Hill
    "08043": (39.850, -74.965),  # Voorhees
    "08081": (39.735, -74.975),  # Sicklerville
    "08102": (39.950, -75.120),  # Camden
    "08103": (39.935, -75.110),  # Camden
    "08104": (39.920, -75.110),  # Camden
    "08105": (39.950, -75.090),  # Camden
    "08108": (39.915, -75.070),  # Collingswood
    "08110": (39.970, -75.060),  # Pennsauken (FBSJ warehouse)
    # Gloucester County
    "08028": (39.700, -75.110),  # Glassboro
    "08051": (39.785, -75.175),  # Mantua
    "08066": (39.830, -75.240),  # Paulsboro
    "08080": (39.750, -75.120),  # Sewell
    "08085": (39.750, -75.310),  # Swedesboro
    "08094": (39.670, -74.990),  # Williamstown
    "08096": (39.830, -75.150),  # Woodbury
    "08312": (39.660, -75.090),  # Clayton
    # Burlington County
    "08015": (39.970, -74.570),  # Browns Mills
    "08016": (40.070, -74.850),  # Burlington
    "08046": (40.030, -74.890),  # Willingboro
    "08054": (39.950, -74.905),  # Mount Laurel
    "08055": (39.860, -74.820),  # Medford
    "08057": (39.970, -74.950),  # Moorestown
    "08060": (39.995, -74.790),  # Mount Holly
    "08075": (40.030, -74.960),  # Riverside / Delran
    "08505": (40.150, -74.710),  # Bordentown
    # Salem County
    "08067": (39.750, -75.410),  # Pedricktown
    "08069": (39.715, -75.465),  # Penns Grove / Carneys Point
    "08070": (39.650, -75.515),  # Pennsville
    "08079": (39.570, -75.470),  # Salem
    "08098": (39.650, -75.330),  # Woodstown
    "08318": (39.590, -75.170),  # Elmer
}


class UnknownZip(KeyError):
    pass


Point = tuple[float, float]

# FBSJ warehouse, 1501 John Tipton Blvd, Pennsauken (ZIP 08110 centroid; close enough
# for trip lengths measured in tens of miles).
WAREHOUSE: Point = ZIP_CENTROIDS["08110"]


def zip_point(zip_code: str) -> Point:
    try:
        return ZIP_CENTROIDS[zip_code]
    except KeyError:
        raise UnknownZip(f"No centroid for ZIP {zip_code}; add it to matcher/geo.py") from None


def add_zip_centroids(points: dict[str, Point]) -> list[str]:
    """Add centroids for ZIPs not listed above (e.g. the average location of the
    agencies in a ZIP, from FBSJ's Partner Master). Never overwrites. Returns the ZIPs added."""
    added = [z for z in points if z not in ZIP_CENTROIDS]
    for z in added:
        ZIP_CENTROIDS[z] = points[z]
    return added


def miles(p: Point, q: Point) -> float:
    """Great-circle ("as the crow flies") distance in miles."""
    (lat1, lon1), (lat2, lon2) = p, q
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(a))


def miles_between(zip_a: str, zip_b: str) -> float:
    """Distance in miles between two ZIP centroids."""
    return miles(zip_point(zip_a), zip_point(zip_b))
