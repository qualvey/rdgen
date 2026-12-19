#!/usr/bin/env python3
"""
One-click builder for incoming-only (slave) RustDesk clients (Windows & macOS)
via qualvey/rdgen GitHub Actions.

Run with:
    uv run --with pyzipper python3 scripts/build_slave.py
"""

import argparse
import base64
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pyzipper

REPO = "qualvey/rdgen"
CONFIG_STATE_PATH = Path.home() / ".config" / "rustdesk" / "slave_build.json"
DEFAULT_SERVER = "desk.ryugo.org"
DEFAULT_PORT = "21116"
DEFAULT_API_SERVER = "http://desk.ryugo.org:21114"
DEFAULT_KEY = "5XCkEnvd4WmtfV9+u9VkWDe0G824j4amXukfN2JjDWs="


def gh_cmd() -> list[str]:
    if shutil.which("gh"):
        # Verify shim works
        res = subprocess.run(["gh", "--version"], capture_output=True, text=True)
        if res.returncode == 0:
            return ["gh"]
    return ["mise", "x", "gh@2.106.0", "--", "gh"]


def run_gh(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    cmd = gh_cmd() + args
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{res.stderr.strip()}")
    return res


def gen_secret(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def load_or_init_state(override_password: str | None) -> dict:
    CONFIG_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state = {}
    if CONFIG_STATE_PATH.exists():
        state = json.loads(CONFIG_STATE_PATH.read_text(encoding="utf-8"))
    changed = False
    if not state.get("zip_password"):
        state["zip_password"] = gen_secret(28)
        changed = True
    if override_password:
        state["permanent_password"] = override_password
        changed = True
    elif not state.get("permanent_password"):
        state["permanent_password"] = gen_secret(16)
        changed = True
    if changed:
        CONFIG_STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.chmod(CONFIG_STATE_PATH, 0o600)
    return state


def build_secrets_payload(
    *,
    server: str,
    port: str,
    api_server: str,
    key: str,
    appname: str,
    filename: str,
    permanent_password: str,
) -> dict:
    decoded_custom = {
        "conn-type": "incoming",
        "disable-settings": "Y",
        "app-name": appname,
        "password": permanent_password,
        "enable-lan-discovery": "Y",
        "allow-auto-disconnect": "N",
        "default-settings": {},
        "override-settings": {
            "access-mode": "full",
            "enable-keyboard": "Y",
            "enable-clipboard": "Y",
            "enable-file-transfer": "Y",
            "enable-audio": "Y",
            "enable-tunnel": "Y",
            "enable-remote-restart": "Y",
            "enable-record-session": "Y",
            "enable-block-input": "Y",
            "allow-remote-config-modification": "N",
            "direct-server": "N",
            "verification-method": "use-permanent-password",
            "approve-mode": "password",
            "allow-hide-cm": "Y",
            "allow-remove-wallpaper": "Y",
            "enable-remote-printer": "Y",
            "enable-camera": "Y",
            "enable-terminal": "Y",
            "custom-rendezvous-server": server,
            "api-server": api_server,
        },
    }
    encoded_custom = base64.b64encode(
        json.dumps(decoded_custom).encode("ascii")
    ).decode("ascii")

    return {
        "server": server,
        "serverPort": port,
        "key": key,
        "apiServer": api_server,
        "custom": encoded_custom,
        "uuid": str(uuid.uuid4()),
        "iconlink_url": "https://raw.githubusercontent.com/qualvey/rdgen/refs/heads/master/assets/diandian_icon.png",
        "iconlink_uuid": "false",
        "iconlink_file": "false",
        "diandianMinimal": "true",
        "logolink_url": "false",
        "logolink_uuid": "false",
        "logolink_file": "false",
        "privacylink_url": "false",
        "privacylink_uuid": "false",
        "privacylink_file": "false",
        "appname": appname,
        "genurl": "",
        "urlLink": "https://rustdesk.com",
        "downloadLink": "https://rustdesk.com/download",
        "delayFix": "true",
        "rdgen": "true",
        "xOffline": "false",
        "removeNewVersionNotif": "true",
        "update_public_key": "",
        "compname": "Purslane Ltd",
        "androidappid": "com.carriez.flutter_hbb",
        "filename": filename,
    }


def latest_run_id(workflow: str) -> int | None:
    res = run_gh(
        [
            "run",
            "list",
            "-R",
            REPO,
            "--workflow",
            workflow,
            "--limit",
            "1",
            "--json",
            "databaseId",
        ]
    )
    items = json.loads(res.stdout or "[]")
    return items[0]["databaseId"] if items else None


def wait_for_new_run(workflow: str, prev_id: int | None, timeout: int = 60) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rid = latest_run_id(workflow)
        if rid and rid != prev_id:
            return rid
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {workflow} run to appear")


def wait_for_setup_jobs(run_ids: list[int], timeout: int = 180) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        all_done = True
        for rid in run_ids:
            res = run_gh(
                ["run", "view", str(rid), "-R", REPO, "--json", "jobs"]
            )
            jobs = json.loads(res.stdout).get("jobs", [])
            setup_jobs = [j for j in jobs if "setup" in j.get("name", "").lower()]
            if not setup_jobs or any(j.get("status") != "completed" for j in setup_jobs):
                all_done = False
                break
        if all_done:
            return
        time.sleep(5)
    print("Warning: setup jobs still running after timeout; cleaning up temp release anyway.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build custom RustDesk slave clients")
    parser.add_argument("--platforms", default="windows,macos", help="Comma-separated: windows,macos")
    parser.add_argument("--version", default="1.5.0", help="RustDesk version tag")
    parser.add_argument("--app-version", default="1.0.0", help="Custom app version string")
    parser.add_argument("--appname", default="DiandianSupport", help="Custom app name")
    parser.add_argument("--filename", default="diandian-support", help="Output installer base filename")
    parser.add_argument("--password", default=None, help="Permanent password (default: saved/generated)")
    parser.add_argument("--outdir", default="dist", help="Local output directory for artifacts")
    parser.add_argument("--no-wait", action="store_true", help="Return after setup completes without waiting for full build")
    args = parser.parse_args()

    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    workflow_map = {
        "windows": "generator-windows.yml",
        "macos": "generator-macos.yml",
    }
    for p in platforms:
        if p not in workflow_map:
            print(f"Unsupported platform: {p}", file=sys.stderr)
            return 1

    state = load_or_init_state(args.password)
    print(f"Using saved config state: {CONFIG_STATE_PATH}")
    print(f"Permanent password: {state['permanent_password']}")

    # Sync ZIP_PASSWORD secret to GitHub repo
    print("Syncing ZIP_PASSWORD secret to GitHub...")
    subprocess.run(
        gh_cmd() + ["secret", "set", "ZIP_PASSWORD", "-R", REPO, "--body", state["zip_password"]],
        check=True,
    )

    payload = build_secrets_payload(
        server=DEFAULT_SERVER,
        port=DEFAULT_PORT,
        api_server=DEFAULT_API_SERVER,
        key=DEFAULT_KEY,
        appname=args.appname,
        filename=args.filename,
        permanent_password=state["permanent_password"],
    )

    short_id = uuid.uuid4().hex[:10]
    release_tag = f"secrets-tmp-{short_id}"
    zip_name = f"secrets_{short_id}.zip"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        json_path = tmp / "secrets.json"
        zip_path = tmp / zip_name
        json_path.write_text(json.dumps(payload), encoding="utf-8")

        with pyzipper.AESZipFile(
            zip_path, "w", compression=pyzipper.ZIP_LZMA, encryption=pyzipper.WZ_AES
        ) as zf:
            zf.setpassword(state["zip_password"].encode("utf-8"))
            zf.write(json_path, arcname="secrets.json")

        print(f"Creating temporary release {release_tag}...")
        run_gh(
            [
                "release",
                "create",
                release_tag,
                str(zip_path),
                "-R",
                REPO,
                "--prerelease",
                "--title",
                release_tag,
                "--notes",
                "Temporary encrypted build config",
            ]
        )

        run_ids: dict[str, int] = {}
        try:
            direct_url = f"https://github.com/{REPO}/releases/download/{release_tag}/{zip_name}"
            zip_url_json = json.dumps({"direct_url": direct_url})

            for p in platforms:
                wf = workflow_map[p]
                prev = latest_run_id(wf)
                print(f"Triggering {wf}...")
                run_gh(
                    [
                        "workflow",
                        "run",
                        wf,
                        "-R",
                        REPO,
                        "-f",
                        f"version={args.version}",
                        "-f",
                        f"app_version={args.app_version}",
                        "-f",
                        f"zip_url={zip_url_json}",
                    ]
                )
                rid = wait_for_new_run(wf, prev)
                run_ids[p] = rid
                print(f"  -> {p} run started: https://github.com/{REPO}/actions/runs/{rid}")

            print("Waiting for setup jobs to download encrypted secrets...")
            wait_for_setup_jobs(list(run_ids.values()))
        finally:
            print(f"Cleaning up temporary release {release_tag}...")
            run_gh(["release", "delete", release_tag, "-R", REPO, "-y", "--cleanup-tag"], check=False)

    if args.no_wait:
        print("Setup finished and temporary release deleted. Builds continue on GitHub Actions.")
        return 0

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    for p, rid in run_ids.items():
        print(f"Watching {p} run {rid}...")
        subprocess.run(gh_cmd() + ["run", "watch", str(rid), "-R", REPO, "--exit-status"], check=True)
        dest = outdir / p
        dest.mkdir(parents=True, exist_ok=True)
        print(f"Downloading artifacts for {p} into {dest}...")
        run_gh(["run", "download", str(rid), "-R", REPO, "-p", f"{p}-*", "-D", str(dest)])

    print(f"All builds completed! Installers saved under: {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
