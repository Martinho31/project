"""Midwest city footprint used by the seed generator. Approximate city-center
coordinates — good enough for a synthetic fleet, not for billing."""

MIDWEST_CITIES = [
    ("Minneapolis", "MN", 44.9778, -93.2650),
    ("Eagan", "MN", 44.8041, -93.1668),
    ("Rochester", "MN", 44.0121, -92.4802),
    ("Duluth", "MN", 46.7867, -92.1005),
    ("St. Cloud", "MN", 45.5579, -94.1632),
    ("Chicago", "IL", 41.8781, -87.6298),
    ("Rockford", "IL", 42.2711, -89.0940),
    ("Peoria", "IL", 40.6936, -89.5890),
    ("Springfield", "IL", 39.7817, -89.6501),
    ("Milwaukee", "WI", 43.0389, -87.9065),
    ("Madison", "WI", 43.0731, -89.4012),
    ("Eau Claire", "WI", 44.8113, -91.4985),
    ("Green Bay", "WI", 44.5133, -88.0133),
    ("Des Moines", "IA", 41.5868, -93.6250),
    ("Cedar Rapids", "IA", 41.9779, -91.6656),
    ("Davenport", "IA", 41.5236, -90.5776),
    ("Kansas City", "MO", 39.0997, -94.5786),
    ("St. Louis", "MO", 38.6270, -90.1994),
    ("Springfield", "MO", 37.2090, -93.2923),
    ("Omaha", "NE", 41.2565, -95.9345),
    ("Lincoln", "NE", 40.8136, -96.7026),
    ("Indianapolis", "IN", 39.7684, -86.1581),
    ("Fort Wayne", "IN", 41.0793, -85.1394),
    ("South Bend", "IN", 41.6764, -86.2520),
    ("Columbus", "OH", 39.9612, -82.9988),
    ("Cincinnati", "OH", 39.1031, -84.5120),
    ("Cleveland", "OH", 41.4993, -81.6944),
    ("Toledo", "OH", 41.6528, -83.5379),
    ("Detroit", "MI", 42.3314, -83.0458),
    ("Grand Rapids", "MI", 42.9634, -85.6681),
    ("Lansing", "MI", 42.7325, -84.5555),
    ("Wichita", "KS", 37.6872, -97.3301),
    ("Sioux Falls", "SD", 43.5446, -96.7311),
]

# Rough DAT-style Key Market Area codes for the repositioning-value seam (Milestone 3).
# Keyed by (city, state) since city names are not unique across this footprint
# (there is a Springfield in both IL and MO).
KMA_BY_CITY = {
    ("Minneapolis", "MN"): "MSP", ("Eagan", "MN"): "MSP", ("Rochester", "MN"): "RST",
    ("Duluth", "MN"): "DLH", ("St. Cloud", "MN"): "STC", ("Chicago", "IL"): "CHI",
    ("Rockford", "IL"): "RFD", ("Peoria", "IL"): "PIA", ("Springfield", "IL"): "SPI",
    ("Milwaukee", "WI"): "MKE", ("Madison", "WI"): "MSN", ("Eau Claire", "WI"): "EAU",
    ("Green Bay", "WI"): "GRB", ("Des Moines", "IA"): "DSM", ("Cedar Rapids", "IA"): "CID",
    ("Davenport", "IA"): "DVN", ("Kansas City", "MO"): "MKC", ("St. Louis", "MO"): "STL",
    ("Springfield", "MO"): "SGF", ("Omaha", "NE"): "OMA", ("Lincoln", "NE"): "LNK",
    ("Indianapolis", "IN"): "IND", ("Fort Wayne", "IN"): "FWA", ("South Bend", "IN"): "SBN",
    ("Columbus", "OH"): "CMH", ("Cincinnati", "OH"): "CVG", ("Cleveland", "OH"): "CLE",
    ("Toledo", "OH"): "TOL", ("Detroit", "MI"): "DET", ("Grand Rapids", "MI"): "GRR",
    ("Lansing", "MI"): "LAN", ("Wichita", "KS"): "ICT", ("Sioux Falls", "SD"): "FSD",
}
