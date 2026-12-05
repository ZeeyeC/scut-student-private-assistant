"""Run a copied portable App with empty isolated data; never touch another service."""
import argparse, json, shutil, subprocess, tempfile, time
from pathlib import Path
import httpx
from app.launcher import desktop_config, service_identity

parser = argparse.ArgumentParser()
parser.add_argument("--app", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
origin = "http://127.0.0.1:5173"
with httpx.Client(base_url=origin, trust_env=False, timeout=10) as client:
    try:
        client.get("/api/healthz", timeout=1)
    except httpx.ConnectError:
        pass
    else:
        raise SystemExit(
            "5173 occupied; existing service preserved, first-run simulation not started"
        )
    with tempfile.TemporaryDirectory(prefix="campus-new-user-") as directory:
        root = Path(directory).resolve()
        app = root / "Applications/课间桌宠.app"
        shutil.copytree(args.app, app, symlinks=True)
        resources = app / "Contents/Resources"
        assert not (resources / "source-project.txt").exists()
        data = root / "empty-user-data"
        data.mkdir()
        assert not list(data.iterdir())
        (data / ".campus-isolated-acceptance").write_text("isolated\n", encoding="utf-8")
        service = resources / "service"
        embedded = service / "_internal"
        expected = service_identity(desktop_config(data, embedded, project=False))
        process = subprocess.Popen(
            [str(app / "Contents/MacOS/CampusPet"), "--data-dir", str(data)],
            cwd=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        owned = False
        try:
            for _ in range(300):
                if process.poll() is not None:
                    raise RuntimeError(
                        "Copied App exited before first launch; another running App may own the bundle ID"
                    )
                try:
                    health = client.get("/api/healthz", timeout=1).json()
                    if any(health.get(k) != v for k, v in expected.items()):
                        raise RuntimeError("Service identity differs; no data changed")
                    owned = True
                    assert health["model_configured"] is False
                    assert "campus-browser-bridge-v1" in health.get("capabilities", [])
                    assert "timetable-ics-v1" in health.get("capabilities", [])
                    break
                except httpx.ConnectError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Fresh App startup timed out")
            csrf = client.get("/api/csrf").json()["csrf_token"]
            headers = {"Origin": origin, "X-CSRF-Token": csrf}
            response = client.post("/api/local/session", json={}, headers=headers)
            response.raise_for_status()
            runtime = client.get("/api/local/runtime-status")
            runtime.raise_for_status()
            assert "can_stop" in runtime.json()
            assert client.get("/api/tasks").json() == [] and client.get("/api/courses").json() == []
            result = {
                "passed": True,
                "scope": "Copied actual App + bundled frozen backend; empty isolated data; no developer source linkage; no paid model calls",
                "checks": [
                    "portable bundle has no source-project marker",
                    "App starts from copied location",
                    "fresh local SQLite identity",
                    "no tasks or courses from developer",
                    "campus browser bridge and zero-plugin .ics capabilities advertised",
                ],
                "limits": [
                    "Same macOS account with an empty explicit data directory, not a new OS account",
                    "No real school credentials or genuine school timetable acceptance",
                ],
            }
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            print(json.dumps(result, ensure_ascii=False))
        finally:
            if owned:
                try:
                    csrf = client.get("/api/csrf").json()["csrf_token"]
                    client.post(
                        "/api/local/session",
                        json={},
                        headers={"Origin": origin, "X-CSRF-Token": csrf},
                    ).raise_for_status()
                    client.post(
                        "/api/local/shutdown",
                        json={},
                        headers={"Origin": origin, "X-CSRF-Token": csrf},
                    ).raise_for_status()
                    for _ in range(100):
                        try:
                            client.get("/api/healthz", timeout=1)
                            time.sleep(0.1)
                        except httpx.ConnectError:
                            break
                except Exception as error:
                    raise RuntimeError(
                        "Could not shut down the isolated first-run backend"
                    ) from error
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
