import asyncio, json, sys, os
sys.path.insert(0, "."); sys.path.insert(0, "tests")
import tempfile, pathlib
from datetime import datetime, timezone, timedelta
tmp = pathlib.Path(tempfile.mkdtemp())
os.environ["AGENT_IMPL"]="fake"; os.environ["REPORT_TEST_SUPPORT"]="1"
os.environ["REPORT_SESSION_DB_PATH"]=str(tmp/"db"); os.environ["REPORT_LOG_DIR"]=str(tmp/"logs")
os.environ["REPORT_ENV_FILE"]=str(tmp/"no.env")
from app.config import get_settings
get_settings.cache_clear()
from app.config import Settings
settings = Settings()
from app.services import clock
clock.set_fixed(datetime(2026, 12, 11, 9, 0, 0, tzinfo=timezone(timedelta(hours=8))))
from app.storage.sqlite_store import Store
from fastapi.testclient import TestClient
from app.main import create_app
import test_report_architecture_closure as C
store = Store(str(tmp/"db"))
client = TestClient(create_app(settings=settings, store=store), raise_server_exceptions=False)
store.create_report("rpt-x", "t", "tester", C.template_with(C.bound_line_component()), "2026")
created = client.post("/api/reports", json={"name": "精确修订弹窗验收", "template": {
    "title": "精确修订弹窗验收", "accent": "#4272ff",
    "grid": {"preset": "4x3", "columns": 4, "rows": 3},
    "sections": [{"id": "comp-a", "title": "趋势A", "type": "line",
                  "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                  "dataSlots": [{"id": "temperatureTrend", "label": "T", "description": "",
                                 "shape": "line", "valueType": "rows", "required": True,
                                 "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
                  "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                      "targetType": "line"}],
                  "options": {"xAxis": {"type": "category", "data": ["一"]},
                              "yAxis": {"type": "value"},
                              "series": [{"type": "line", "data": [1, 2, 3],
                                          "lineStyle": {"color": "#4272ff", "width": 2}}]}}]}})
rid = created.json()["reportId"]
got = client.get(f"/api/reports/{rid}").json()
comp = got["template"]["sections"][0]
print("has options:", "options" in comp, json.dumps(comp.get("options"), ensure_ascii=False)[:200])
