import requests
from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel
from typing import Dict, List, Tuple

app = FastAPI(title="Vehicle Maintenance Scheduler")

LOG_URL = "http://4.224.186.213/evaluation-service/logs"
DEPOTS_URL = "http://4.224.186.213/evaluation-service/depots"
VEHICLES_URL = "http://4.224.186.213/evaluation-service/vehicles"


class Depot(BaseModel):
    ID: int
    MechanicHours: int


class Vehicle(BaseModel):
    TaskID: str
    Duration: int
    Impact: int


class ScheduleResult(BaseModel):
    depot_id: int
    mechanic_hours: int
    total_duration: int
    total_impact: int
    selected_tasks: List[Vehicle]
    skipped_tasks: int


def log_event(stack: str, level: str, package: str, message: str) -> None:
    payload = {
        "stack": stack,
        "level": level,
        "package": package,
        "message": message,
    }
    try:
        requests.post(LOG_URL, json=payload, timeout=2)
    except requests.RequestException:
        pass


@app.middleware("http")
async def request_logger(request: Request, call_next):
    path = request.url.path
    method = request.method
    log_event("backend", "info", "middleware", f"Request start {method} {path}")
    response = await call_next(request)
    log_event("backend", "info", "middleware", f"Request end {method} {path} {response.status_code}")
    return response


def build_external_headers(request: Request) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    auth = request.headers.get("authorization")
    if auth:
        headers["Authorization"] = auth
    api_key = request.headers.get("x-api-key")
    if api_key:
        headers["X-API-Key"] = api_key
    return headers


def fetch_json(url: str, headers: Dict[str, str]) -> dict:
    try:
        response = requests.get(url, headers=headers, timeout=6)
        if response.status_code != 200:
            log_event("backend", "error", "fetcher", f"Fetch failed {url} status={response.status_code}")
            raise HTTPException(status_code=502, detail="Failed to fetch external data")
        return response.json()
    except requests.RequestException as exc:
        log_event("backend", "error", "fetcher", f"Fetch error {url} error={exc}")
        raise HTTPException(status_code=502, detail="External service unavailable")


def load_depots(headers: Dict[str, str]) -> List[Depot]:
    data = fetch_json(DEPOTS_URL, headers)
    raw = data.get("depots") or data
    depots: List[Depot] = []
    for item in raw:
        try:
            depots.append(Depot.parse_obj(item))
        except Exception:
            continue
    log_event("backend", "debug", "service", f"Loaded {len(depots)} depots")
    return depots


def load_vehicles(headers: Dict[str, str]) -> List[Vehicle]:
    data = fetch_json(VEHICLES_URL, headers)
    raw = data.get("vehicles") or data
    vehicles: List[Vehicle] = []
    for item in raw:
        try:
            vehicles.append(Vehicle.parse_obj(item))
        except Exception:
            continue
    log_event("backend", "debug", "service", f"Loaded {len(vehicles)} vehicles")
    return vehicles


def choose_tasks(vehicles: List[Vehicle], capacity: int) -> Tuple[List[Vehicle], int, int]:
    sorted_tasks = sorted(
        vehicles,
        key=lambda v: (
            v.Impact / v.Duration if v.Duration else 0,
            v.Impact,
        ),
        reverse=True,
    )
    selected: List[Vehicle] = []
    total_duration = 0
    total_impact = 0
    for vehicle in sorted_tasks:
        if total_duration + vehicle.Duration > capacity:
            continue
        selected.append(vehicle)
        total_duration += vehicle.Duration
        total_impact += vehicle.Impact
    log_event(
        "backend",
        "info",
        "scheduler",
        f"Selected {len(selected)} tasks for capacity={capacity}, impact={total_impact}, duration={total_duration}",
    )
    return selected, total_duration, total_impact


@app.get("/")
def root() -> dict:
    return {
        "service": "Vehicle Maintenance Scheduler",
        "description": "Use /depots, /vehicles, or /depots/{id}/schedule",
    }


@app.get("/depots")
def get_depots(request: Request) -> dict:
    headers = build_external_headers(request)
    depots = load_depots(headers)
    return {"depots": [depot.dict() for depot in depots]}


@app.get("/vehicles")
def get_vehicles(request: Request) -> dict:
    headers = build_external_headers(request)
    vehicles = load_vehicles(headers)
    return {"vehicles": [vehicle.dict() for vehicle in vehicles]}


@app.get("/depots/{depot_id}/schedule")
def get_schedule(
    depot_id: int,
    request: Request,
    method: str = Query("greedy", regex="^(greedy)$"),
) -> ScheduleResult:
    headers = build_external_headers(request)
    depots = load_depots(headers)
    depot = next((d for d in depots if d.ID == depot_id), None)
    if depot is None:
        log_event("backend", "warn", "scheduler", f"Depot {depot_id} not found")
        raise HTTPException(status_code=404, detail="Depot not found")
    vehicles = load_vehicles(headers)
    selected, total_duration, total_impact = choose_tasks(vehicles, depot.MechanicHours)
    skipped = len(vehicles) - len(selected)
    return ScheduleResult(
        depot_id=depot_id,
        mechanic_hours=depot.MechanicHours,
        total_duration=total_duration,
        total_impact=total_impact,
        selected_tasks=selected,
        skipped_tasks=skipped,
    )
