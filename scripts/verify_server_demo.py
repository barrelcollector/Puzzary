"""Check the public demo allowlist independently of Compose."""
from app.server_demo import allows

for method, path in (
    ("GET", "/"), ("GET", "/demo/tour"), ("GET", "/demo/puzzles/sample"),
    ("POST", "/demo/start"), ("POST", "/api/demo/puzzles/sample/actions"),
    ("GET", "/plugins/maze/static/play.js"), ("GET", "/static/styles.css"),
):
    assert allows(method, path), (method, path)

for method, path in (
    ("GET", "/admin"), ("POST", "/admin/settings"), ("GET", "/login"),
    ("POST", "/register"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("POST", "/api/puzzles/generate"), ("GET", "/plugins/maze/install"),
    ("GET", "/plugins/other/static/play.js"), ("GET", "/static/../.env"),
    ("DELETE", "/demo/reset"), ("POST", "/demo-operator/reset"),
):
    assert not allows(method, path), (method, path)

print("Demo visitor access is restricted to play, tour, and public assets.")
