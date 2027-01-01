"""Check the public demo allowlist independently of Compose."""
from app.server_demo import ROOM_ID, allows

for method, path in (
    ("GET", "/"), ("GET", "/login"), ("GET", "/demo/puzzles/sample"),
    ("GET", "/library"), ("GET", "/generate"), ("GET", "/admin/puzzles"),
    ("GET", f"/api/groups/{ROOM_ID}"), ("POST", "/demo/sign-in"),
    ("POST", "/api/demo/puzzles/sample/actions"),
    ("GET", "/plugins/maze/static/play.js"), ("GET", "/static/styles.css"),
):
    assert allows(method, path), (method, path)

for method, path in (
    ("GET", "/admin"), ("POST", "/admin/settings"), ("POST", "/login"),
    ("POST", "/demo/start"), ("POST", "/web/puzzles/generate"),
    ("POST", "/admin/puzzles/sample/metadata"), ("POST", f"/api/groups/{ROOM_ID}/actions"),
    ("POST", "/api/groups/join"), ("GET", "/api/groups/other"), ("GET", "/account"),
    ("POST", "/register"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("POST", "/api/puzzles/generate"), ("GET", "/plugins/maze/install"),
    ("GET", "/plugins/other/static/play.js"), ("GET", "/static/../.env"),
    ("DELETE", "/demo/reset"), ("POST", "/demo-operator/reset"),
):
    assert not allows(method, path), (method, path)

print("Demo account sign-in, permitted pages, and browser-scoped play pass the visitor boundary.")
