"""Shared paths and endpoints.

Endpoint URLs are the documented ones as of 2026-08. SEPTA has moved these
before. If a feed 404s, check https://www3.septa.org/developer/ and fix here --
nothing else references URLs directly.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DERIVED_DIR = DATA_DIR / "derived"

for _d in (RAW_DIR, DERIVED_DIR):
    _d.mkdir(parents=True, exist_ok=True)

USER_AGENT = "septa-gap-analysis/0.1 (independent transit research)"

# --- real-time feeds (no history published; must be archived live) ---
RT_ENDPOINTS = {
    "vehicle_positions": "https://www3.septa.org/gtfsrt/septa-pa-us/Vehicle/rtVehiclePosition.pb",
    "trip_updates": "https://www3.septa.org/gtfsrt/septa-pa-us/Trip/rtTripUpdates.pb",
    "transitview": "https://www3.septa.org/api/TransitViewAll/index.php",
    # Alerts are not optional for a before/after design. A comparison route that
    # was detoured for three weeks looks like it had a genuine speed change, and
    # nothing in the vehicle feed tells you which it was.
    "service_alerts": "https://www3.septa.org/gtfsrt/septa-pa-us/Service/rtServiceAlerts.pb",
}

# --- static / historical sources ---
# GTFS static lives in a git repo, so `git log` on it reconstructs the network
# as scheduled on any past date. That is the before/after baseline, free.
GTFS_STATIC_REPO = "https://github.com/septadev/GTFS.git"
GTFS_STATIC_ZIP = "https://www3.septa.org/developer/gtfs_public.zip"

# Stop-level average daily boardings, fall 2014-present. The crown jewel:
# it is the only public dataset fine-grained enough to second-guess a
# route-level redesign. Resource ids change; look them up on the dataset page.
RIDERSHIP_DATASET_PAGE = "https://opendataphilly.org/datasets/septa-ridership-statistics/"

# Census: vehicle availability by block group is the single best proxy for
# transit dependence. B08201 = household size by vehicles available.
ACS_YEAR = 2023
ACS_BASE = "https://api.census.gov/data/{year}/acs/acs5"
ACS_TABLES = {
    "vehicles": "B08201",  # households by vehicles available
    "income": "B19013",  # median household income
    "race": "B03002",  # race/ethnicity (for Title VI style equity cuts)
    "tenure": "B25003",
}

# LEHD LODES: jobs by workplace census block, split by sector and wage tier.
# WAC = workplace area characteristics. Gives you where the low-wage and
# off-peak-shift jobs actually are -- the demand a peak-commute model misses.
LODES_VERSION = "LODES8"
LODES_WAC = "https://lehd.ces.census.gov/data/lodes/{ver}/pa/wac/pa_wac_S000_JT00_{year}.csv.gz"
LODES_YEAR = 2022

# Philadelphia counties in the SEPTA service district (FIPS, PA = state 42).
SEPTA_COUNTY_FIPS = {
    "philadelphia": "101",
    "delaware": "045",
    "montgomery": "091",
    "bucks": "017",
    "chester": "029",
}

# Routes eliminated by the August 24, 2025 emergency budget cuts (20% service
# reduction against a $213M deficit). Restored after Gov. Shapiro freed $394M in
# capital funds for operations -- route 35 reappears in GTFS feed v202602150.
#
# This list exists because it overlaps almost entirely with the New Bus Network
# elimination list, which is the single most important thing to know about the
# ridership evidence: every Phase-1 route was already cut for months and then
# brought back. Ridership measured after that episode is not steady-state, and
# citing it to justify permanent elimination is circular.
ELIMINATED_2025 = [
    "1", "8", "12", "19", "30", "31", "35", "47M", "50", "62", "73", "78", "80",
    "88", "89", "91", "106", "120", "126", "133", "150", "201", "204", "206",
    "311", "452", "461", "462", "476", "478", "484", "BLVD DIR", "MANN LOOP",
]

# Routes in each phase of the New Bus Network rollout. Phase 1 is the natural
# experiment: archive these before the change or lose the counterfactual.
NBN_PHASES = {
    "2026-08": ["35", "47M", "62", "78", "80", "89", "106"],
    "2027-02": ["1", "30", "92", "150", "201", "204", "206"],
    "2027-06": ["90", "139"],
}
