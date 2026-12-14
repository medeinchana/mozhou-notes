"""Provision one personal relay. OAuth stays in Wrangler. Never copy a pairing key to the Worker."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def run():
    here = Path(__file__).resolve().parent
    root = Path(os.environ.get("SHIZHI_DATA_ROOT") or here.parent / "backend")
    path = root.resolve() / "config" / "remote_link.json"
    cli = here / "node_modules/wrangler/wrangler-dist/cli.js"
    command = ["node", "--no-warnings", str(cli)]
    env = dict(os.environ, WRANGLER_SEND_METRICS="false", WRANGLER_HIDE_BANNER="true", NO_COLOR="1")

    def wr(*args):
        return subprocess.check_output([*command, *args], cwd=here, env=env, timeout=90).decode().strip()

    who = json.loads(wr("whoami", "--json"))
    accounts = [a["id"] for a in who.get("accounts", [])]
    chosen = env.get("CLOUDFLARE_ACCOUNT_ID")
    if chosen not in accounts:
        if len(accounts) != 1 or chosen:
            raise SystemExit("请登录 Wrangler，并在多个账号中用 CLOUDFLARE_ACCOUNT_ID 指定部署目标。")
        chosen = accounts[0]
    env["CLOUDFLARE_ACCOUNT_ID"] = chosen
    token = wr("auth", "token")

    def check(endpoint):
        url = f"https://api.cloudflare.com/client/v4/accounts/{chosen}/workers/{endpoint}"
        try:
            with urlopen(Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=25) as response:
                result = json.load(response)
        except HTTPError as exc:
            if exc.code == 404 and any(e.get("code") == 10007 for e in json.load(exc).get("errors", [])):
                return None
            raise SystemExit(f"Cloudflare 未允许读取 {endpoint}，请确认账号与 Workers 权限。") from None
        if not result.get("success"):
            raise SystemExit("无法核实中继状态，未执行部署。")
        return result["result"]

    domain = check("subdomain")
    if not domain:
        raise SystemExit("请先在 Cloudflare 控制台打开 Workers & Pages，初始化 workers.dev 地址。")
    url = f"https://mozhou-relay.{domain['subdomain']}.workers.dev"
    current = path.read_bytes() if path.exists() else None
    config = json.loads(current) if current is not None else {}
    existing = check("scripts/mozhou-relay/settings") is not None
    if existing and (config.get("url") != url or not config.get("secret")):
        raise SystemExit("账号已有同名中继，且本机没有对应配置。为避免覆盖，已停止。")
    if config.get("url") and config["url"] != url:
        raise SystemExit("本机已连接另一个账号的中继，未更改设置。")

    path.parent.mkdir(exist_ok=True, parents=True)
    config.setdefault("secret", secrets.token_urlsafe(32))
    config.setdefault("devices", {})
    config.setdefault("tailscale", False)
    config.update(url=url, relay=True)

    # Persist the local secret even if the first upload is interrupted, so retrying never rotates it.
    def commit():
        nonlocal current
        if (path.read_bytes() if path.exists() else None) != current:
            raise SystemExit("设备配置有新变化，未覆盖。请停止工作台后重试。")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as fp:
            current = json.dumps(config, ensure_ascii=False).encode()
            fp.write(current)
        Path(fp.name).replace(path)

    if not existing:
        config["relay"] = False
        commit()
    with tempfile.TemporaryDirectory(dir=here / "node_modules") as folder:
        keyfile = Path(folder) / "relay.json"
        keyfile.write_text(json.dumps({"RELAY_SECRET": config["secret"]}), encoding="utf-8")
        wr("deploy", "--secrets-file", str(keyfile))
    config["relay"] = True
    commit()
    print("墨舟中继已部署", url)


if __name__ == "__main__":
    run()
