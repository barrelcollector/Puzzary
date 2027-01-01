"""Check the public demo allowlist independently of Compose."""
from app.server_demo import LIVE_SOCKET, ROOM_ID, allows
from app.server_demo_groups import allows_action

live_room = "demo-live-1234567890abcdef"

for method, path in (
    ("GET", "/"), ("GET", "/login"), ("GET", "/demo/puzzles/sample"),
    ("GET", "/library"), ("GET", "/generate"), ("GET", "/admin/puzzles"),
    ("GET", f"/api/groups/{ROOM_ID}"), ("POST", "/demo/sign-in"),
    ("POST", "/demo/groups"), ("GET", f"/groups/{live_room}"), ("POST", f"/groups/{live_room}"),
    ("GET", f"/api/groups/{live_room}"), ("POST", f"/api/groups/{live_room}/actions"),
    ("POST", f"/api/groups/{live_room}/presence"),
    ("POST", "/api/demo/puzzles/sample/actions"),
    ("GET", "/plugins/maze/static/play.js"), ("GET", "/static/styles.css"),
):
    assert allows(method, path), (method, path)

for method, path in (
    ("GET", "/admin"), ("POST", "/admin/settings"), ("POST", "/login"),
    ("POST", "/demo/start"), ("POST", "/web/puzzles/generate"),
    ("POST", "/admin/puzzles/sample/metadata"), ("POST", f"/api/groups/{ROOM_ID}/actions"),
    ("POST", f"/api/groups/{live_room}/settings"), ("POST", f"/api/groups/{live_room}/close"),
    ("POST", f"/api/groups/{live_room}/guests"), ("POST", "/api/groups/demo-live-short/actions"),
    ("POST", "/api/groups/join"), ("GET", "/api/groups/other"), ("GET", "/account"),
    ("POST", "/register"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("POST", "/api/puzzles/generate"), ("GET", "/plugins/maze/install"),
    ("GET", "/plugins/other/static/play.js"), ("GET", "/static/../.env"),
    ("DELETE", "/demo/reset"), ("POST", "/demo-operator/reset"),
):
    assert not allows(method, path), (method, path)

assert LIVE_SOCKET.fullmatch(f"/api/groups/{live_room}/presence/ws")
assert not LIVE_SOCKET.fullmatch(f"/api/groups/{ROOM_ID}/presence/ws")
assert allows_action("maze", {}, "patch")
assert allows_action("minesweeper", {"status": "playing"}, "flag")
assert allows_action("minesweeper", {"status": "playing"}, "reveal_cell")
assert allows_action("minesweeper", {"status": "lost"}, "reset")
assert not allows_action("minesweeper", {"status": "playing"}, "reset")
assert not allows_action("minesweeper", {"status": "playing"}, "reveal")
assert not allows_action("sudoku", {}, "flag")

print("Temporary rooms, permitted pages, and browser-scoped play pass the demo visitor boundary.")
