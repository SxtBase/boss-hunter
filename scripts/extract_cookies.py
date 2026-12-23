#!/usr/bin/env python3
"""从本机 Chrome profile 抽取 zhipin.com 的登录 cookie(含 HttpOnly), 解密后写成 Playwright storage_state。

Chrome(macOS) cookie 加密方式:
  key = PBKDF2(sha1, password=Keychain "Chrome Safe Storage", salt="saltysalt", iter=1003, dkLen=16)
  密文 = "v10" + AES-128-CBC(key, iv=16*space, plaintext)
  Chrome 130+ 在明文前有 32 字节 domain hash 前缀, 需要剥离。
"""
import subprocess, json, os, sys, hashlib, datetime

CHROME_ROOT = os.path.expanduser("~/Library/Application Support/Google/Chrome")
# boss-hunter/ 的上一级 = 工作区根（与 profile_loader 的 ROOT 一致）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "boss_state.json")
PROFILES = ["Default", "Profile 1", "Profile 2", "Profile 3", "Profile 4"]


def get_key():
    p = subprocess.run(["security", "find-generic-password", "-w",
                        "-s", "Chrome Safe Storage", "-a", "Chrome"],
                       capture_output=True, text=True)
    if p.returncode != 0 or not p.stdout.strip():
        raise SystemExit("拿不到 Keychain 密钥: " + p.stderr.strip())
    pw = p.stdout.strip().encode()
    return hashlib.pbkdf2_hmac("sha1", pw, b"saltysalt", 1003, 16)


def decrypt(enc, key):
    if not enc:
        return None
    if not enc.startswith(b"v10") and not enc.startswith(b"v11"):
        try:
            return enc.decode("utf-8")
        except Exception:
            return None
    from Crypto.Cipher import AES
    body = enc[3:]
    if len(body) % 16:
        return None
    pt = AES.new(key, AES.MODE_CBC, b" " * 16).decrypt(body)
    pad = pt[-1]
    if 0 < pad <= 16:
        pt = pt[:-pad]
    # Chrome 130+: 前 32 字节是 sha256(domain) 前缀
    if len(pt) > 32:
        try:
            pt[32:].decode("utf-8")
            pt = pt[32:]
        except UnicodeDecodeError:
            pass
    try:
        return pt.decode("utf-8")
    except UnicodeDecodeError:
        return None


def find_db():
    for prof in PROFILES:
        db = os.path.join(CHROME_ROOT, prof, "Cookies")
        if not os.path.exists(db):
            continue
        q = ("SELECT count(*) FROM cookies WHERE host_key LIKE '%zhipin%';")
        r = subprocess.run(["/usr/bin/sqlite3", db, q], capture_output=True, text=True)
        try:
            n = int((r.stdout or "0").strip() or 0)
        except ValueError:
            n = 0
        if n:
            print(f"[+] 找到 {n} 个 zhipin cookie 于 {prof}")
            return db
    return None


def main():
    key = get_key()
    db = find_db()
    if not db:
        raise SystemExit("所有 profile 里都没找到 zhipin cookie")
    sql = ("SELECT name, host_key, path, is_secure, is_httponly, expires_utc, hex(encrypted_value), value "
           "FROM cookies WHERE host_key LIKE '%zhipin%';")
    r = subprocess.run(["/usr/bin/sqlite3", "-separator", "\x1f", db, sql],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("sqlite3 查询失败: " + r.stderr)

    cookies = []
    for line in r.stdout.strip().split("\n"):
        if not line.strip():
            continue
        parts = line.split("\x1f")
        if len(parts) < 8:
            continue
        name, host, path, secure, httponly, exp, enc_hex, plain = parts[:8]
        enc = bytes.fromhex(enc_hex) if enc_hex else b""
        val = decrypt(enc, key)
        if val is None:
            val = plain or ""
        if not val:
            print(f"    [!] {name} 解密失败, 跳过")
            continue
        try:
            exp_ts = float(exp)
        except ValueError:
            exp_ts = 0
        # Chrome expires_utc: 微秒 since 1601-01-01
        expires = (exp_ts / 1e6 - 11644473600) if exp_ts > 0 else -1
        cookies.append({
            "name": name,
            "value": val,
            "domain": host,
            "path": path or "/",
            "expires": expires,
            "httpOnly": httponly == "1",
            "secure": secure == "1",
            "sameSite": "Lax",
        })
        print(f"    {name:18} len={len(val):4} httpOnly={httponly} exp={datetime.datetime.fromtimestamp(expires).strftime('%Y-%m-%d') if expires>0 else 'session'}")

    if not cookies:
        raise SystemExit("没有可用 cookie")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"cookies": cookies, "origins": []}, f, ensure_ascii=False, indent=1)
    print(f"\n[OK] 已写入 {len(cookies)} 个 cookie -> {OUT}")
    need = {"wt2", "zp_at", "__zp_stoken__"}
    have = {c["name"] for c in cookies}
    print("关键项:", {k: (k in have) for k in need})


if __name__ == "__main__":
    main()
