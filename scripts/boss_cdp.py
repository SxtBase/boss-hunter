"""Boss 直聘自动化引擎（裸 CDP 版）—— 搜索 / JD / 投递 / 对话 / 排期。

为什么不用 Playwright：
    Boss 前端能检测到 Playwright 的 CDP 附着，页面 JS 会主动跳 about:blank。
    这里用 websocket 直接发 CDP 命令，浏览器看到的是普通调试连接。

稳定套路（踩过的坑）：
    1. 打开页面必须用 CDP HTTP 接口 /json/new?url=... 让 Chrome 自己导航；
       附着后用 Page.navigate 会大概率被刷成 about:blank。
    2. 附着要"立刻"做，才能赶在首屏 API 请求之前录制到响应。
    3. 只在需要录 API 时才 Network.enable，否则事件洪水会拖死消息循环。
    4. 别留一堆标签页，Chrome 会变慢直到 evaluate 超时。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import cdp

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")


def _find_chrome():
    """跨平台定位 Chrome 可执行文件（Win / macOS / Linux）"""
    if sys.platform == "darwin":
        cand = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
                "Google Chrome"]
    elif os.name == "nt":
        cand = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ]
    else:
        cand = ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
                "/usr/bin/chromium", "/usr/bin/chromium-browser",
                "/snap/bin/chromium", "google-chrome"]
    for c in cand:
        if os.path.exists(c):
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "chrome"):
        w = shutil.which(name)
        if w:
            return w
    # 最后兜底：macOS 默认路径（原版）
    return "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


CHROME = _find_chrome()

# 账号相关：默认值，可由 profile 覆盖（见 set_profile）
PROFILE_DIR = os.path.join(ROOT, ".boss_profile")
PORT = 9222
_ACTIVE = {"profile": None}


def set_profile(profile):
    """绑定当前人员：Chrome 用户数据目录 + CDP 端口都跟着 profile 走

    换账号 = 换 profile 里的 chrome_profile_dir（指向另一个已登录 Boss 的
    Chrome 用户数据目录），代码不用动。
    """
    global PROFILE_DIR, PORT
    _ACTIVE["profile"] = profile
    if profile is not None:
        PROFILE_DIR = profile.chrome_profile_dir
        PORT = profile.cdp_port
    return profile


def active_profile():
    """惰性加载当前人员。

    ⚠️ 多人员场景下不能静默退回默认值 —— 那会去操作上一个人的账号。
    profiles/ 下只有一个人时自动选；有多个又没指定就抛错，让调用方明确指定。
    """
    if _ACTIVE["profile"] is None:
        import profile_loader as PL
        set_profile(PL.load())      # 失败就让它抛，不要吞
    return _ACTIVE["profile"]


def _port():
    active_profile()
    return PORT

CITY = {
    "全国": "100010000", "北京": "101010100", "上海": "101020100",
    "广州": "101280100", "深圳": "101280600", "杭州": "101210100",
    "成都": "101270100", "南京": "101190100", "武汉": "101200100",
    "西安": "101110100", "苏州": "101190400", "天津": "101030100",
    "重庆": "101040100",
}

# 地域白名单：省份 → 该省在 BOSS 上可能出现的 cityName（省级 city 码在 BOSS 上无效，
# 因此「四川」「广东」这类省份只能走全国搜索 + 按岗位 cityName 过滤）
REGION_CITIES = {
    "四川": {
        "成都", "自贡", "攀枝花", "泸州", "德阳", "绵阳", "广元", "遂宁",
        "内江", "乐山", "南充", "眉山", "宜宾", "广安", "达州", "雅安",
        "巴中", "资阳", "阿坝", "阿坝藏族羌族自治州", "甘孜", "甘孜藏族自治州",
        "凉山", "凉山彝族自治州", "四川",
    },
    "重庆": {"重庆"},
}


def parse_regions(cfg):
    """把 region_allow / job.city 解析成地域列表。

    支持 list、逗号/斜杠/顿号/空格分隔的字符串；
    省份（四川等）和具体城市名都可以混用，如 ["四川", "重庆"] 或 "成都,重庆"。
    返回去重后的列表；"全国" / 空值表示不限制。
    """
    if not cfg:
        return []
    if isinstance(cfg, str):
        parts = re.split(r"[,，/、;；\s]+", cfg.strip())
    else:
        parts = []
        for x in cfg:
            if isinstance(x, str):
                parts.extend(re.split(r"[,，/、;；\s]+", x.strip()))
    out = []
    for s in parts:
        s = s.strip()
        if not s or s in ("全国", "不限", "全部"):
            continue
        if s not in out:
            out.append(s)
    return out


def in_regions(city_name, regions):
    """岗位城市是否落在地域白名单内；未配置白名单或岗位城市为空时放行。"""
    if not regions:
        return True
    c = (city_name or "").strip()
    if not c:
        return True
    for r in regions:
        allowed = REGION_CITIES.get(r)
        if allowed:
            if c in allowed or any(c.startswith(k) for k in allowed if len(k) >= 2):
                return True
        elif c == r or r in c or c in r:
            return True
    return False


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ---------------- 浏览器生命周期 ----------------
def alive(port=None):
    port = port or _port()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2):
            return True
    except Exception:
        return False


def launch(port=None, wait=25):
    port = port or _port()
    """启动真实 Chrome（独立 profile，已登录过 Boss）"""
    if alive(port):
        log("浏览器已在运行 (CDP 就绪)")
        return True
    active_profile()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    args = [
        CHROME,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={PROFILE_DIR}",
        "--profile-directory=Default",
        "--no-first-run", "--no-default-browser-check",
        "--no-sandbox", "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
        "--remote-allow-origins=*",
        "about:blank",
    ]
    log("启动 Chrome ...")
    popen_kw = {}
    if os.name == "nt":
        popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kw["start_new_session"] = True
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **popen_kw)
    for _ in range(wait * 2):
        time.sleep(0.5)
        if alive(port):
            time.sleep(1)
            log("Chrome 就绪")
            return True
    return False


def is_console_target(t):
    """判断这个标签是不是本机监控控制台页面。

    用户经常把 http://127.0.0.1:8787 直接开在 CDP 那个 Chrome 里看进度，
    而投递流程每搜一个关键词都会清一次标签页 —— 监控页就这样被误关。
    BOSS 页面不可能是回环地址，所以凡是 127.0.0.1 / localhost / [::1]
    的页面一律保护，不需要知道控制台具体端口。
    """
    u = (t.get("url") or "").lower()
    if not (u.startswith("http://") or u.startswith("https://")):
        return False
    try:
        host = (urllib.parse.urlsplit(u).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def close_all_pages(keep=None):
    """关掉多余「工作」标签页（Chrome 标签太多会变慢）。

    三条铁律（都是踩过的坑，别改回去）：
      1. 监控控制台标签（本机回环地址）永远不关，否则用户点「开始投递」
         后网页直接消失，以为浏览器崩了。
      2. 必须保留至少一个工作页，否则 Chrome 进程会随之退出，CDP 掉线、
         每个关键词后都要重启 Chrome（登录态/页面状态全丢）。
      3. 如果当前所有标签都是被保护的控制台页，就新开一个 about:blank
         当工作页，而不是去关控制台页。
    """
    try:
        ts = [t for t in cdp.list_targets(_port()) if t.get("type") == "page"]
    except Exception:
        return
    protected = {t["id"] for t in ts if is_console_target(t)}
    workers = [t for t in ts if t["id"] not in protected]

    if not workers and protected:
        # 只剩监控页：补一个空白工作页，千万别动用户正在看的网页
        try:
            cdp.open_page("about:blank", _port())
        except Exception:
            pass
        return

    survivors = set(protected)
    if keep:
        survivors.add(keep)
    if not any(t["id"] in survivors for t in workers):
        survivors.add(workers[0]["id"])
    for t in workers:
        if t["id"] in survivors:
            continue
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{_port()}/json/close/{t['id']}", timeout=5).read()
        except Exception:
            pass


def open_and_attach(url, network=False, settle=0.0):
    """开一个新标签导航到 url 并附着。返回 (page, target_id)

    自愈：若 CDP 未就绪（Chrome 掉线/被杀），先自动拉起 Chrome 再开页，
    避免 JD 详情 / 收藏阶段出现 WinError 10061 连接被拒。
    """
    last = None
    for _ in range(3):
        if not alive(_port()):
            log("CDP 未就绪，自动拉起 Chrome ...")
            launch()
        try:
            t = cdp.open_page(url, _port())
            pg = cdp.attach(t, network=network)
            if settle:
                time.sleep(settle)
            return pg, t["id"]
        except Exception as e:
            # alive() 检查通过但连接瞬间又失效（Chrome 掉线/重启），强制重启重试
            last = e
            log(f"open_and_attach 连接失败({str(e)[:50]})，强制重启 Chrome 重试 ...")
            try:
                launch()
            except Exception:
                pass
            time.sleep(2)
    raise last


def evaluate_retry(pg, expr, tries=3, wait=1.0, await_promise=False):
    """evaluate 偶发超时，重试几次"""
    for i in range(tries):
        try:
            return pg.evaluate(expr, await_promise=await_promise)
        except cdp.CDPError:
            if i == tries - 1:
                raise
            time.sleep(wait)


# ---------------- 搜索 ----------------
PAGE_JS = r"""(async () => {
  const u = '/wapi/zpgeek/search/joblist.json?scene=1&query=%s&city=%s&page=%d&pageSize=%d';
  const r = await fetch(u, {credentials: 'include'});
  const d = await r.json();
  const zd = d.zpData || {};
  return {code: d.code, message: d.message || '',
          total: zd.totalCount || 0, list: zd.jobList || []};
})()"""


def search_api(keyword, city="北京", pages=4, per_page=15):
    """页面内直接调 joblist API 翻页（URL 的 page 参数不管用，只有 API 的有效）

    实测：改页面 URL 的 &page= 到第 3 页就返回重复数据；
          API 的 page 参数能稳定拿到新岗位（300 个岗位可翻 20 页）。
    """
    code = CITY.get(city, "101010100")
    q = urllib.parse.quote(keyword)
    url = f"https://www.zhipin.com/web/geek/jobs?query={q}&city={code}"
    pg, tid = open_and_attach(url, network=False, settle=2.5)
    out, total = [], None
    try:
        for page in range(1, pages + 1):
            js = PAGE_JS % (q, code, page, per_page)
            try:
                r = evaluate_retry(pg, js, tries=2, await_promise=True) or {}
            except Exception as e:
                log(f"  [{keyword}] 第 {page} 页请求失败: {str(e)[:50]}")
                break
            if r.get("code") != 0:
                log(f"  [{keyword}] 第 {page} 页 code={r.get('code')} {r.get('message')}")
                break
            lst = r.get("list") or []
            total = r.get("total") or total
            if not lst:
                break
            out.extend(lst)
            log(f"  [{keyword}] API 第 {page} 页 {len(lst)} 条（该词共 {total} 个）")
            if total and page * per_page >= total:
                break
            time.sleep(3.5)   # 低于 3 秒容易在第 5 页吃到 code=37「环境存在异常」
    finally:
        try:
            pg.close()
        except Exception:
            pass
        close_all_pages()
    return out, total


def _parse_job(s):
    return {
        "id": s.get("encryptJobId"),
        "security_id": s.get("securityId"),
        "title": s.get("jobName"),
        "salary": s.get("salaryDesc"),
        "company": s.get("brandName"),
        "industry": s.get("brandIndustry"),
        "scale": s.get("brandScaleName"),
        "stage": s.get("brandStageName"),
        "city": s.get("cityName"),
        "district": s.get("areaDistrict"),
        "business": s.get("businessDistrict"),
        "exp": s.get("jobExperience"),
        "degree": s.get("jobDegree"),
        "skills": s.get("skills") or [],
        "welfare": s.get("welfareList") or [],
        "boss": s.get("bossName"),
        "boss_title": s.get("bossTitle"),
        "boss_online": s.get("bossOnline"),
        "url": f"https://www.zhipin.com/job_detail/{s.get('encryptJobId')}.html",
    }


def search_one(keyword, city="北京", page=1, settle=1.5):
    """单个关键词搜一页（15 条）。返回 (jobs, total)"""
    code = CITY.get(city, "101010100")
    url = (f"https://www.zhipin.com/web/geek/jobs?query={urllib.parse.quote(keyword)}"
           f"&city={code}&page={page}")
    pg, tid = open_and_attach(url, network=True)
    try:
        rid = pg.wait_response("joblist.json", timeout=22)
        if not rid:
            return [], None
        j = pg.get_json(rid) or {}
        if j.get("code") != 0:
            log(f"  [{keyword}] API code={j.get('code')} {j.get('message')}")
            return [], None
        zd = j.get("zpData") or {}
        jobs = [_parse_job(s) for s in (zd.get("jobList") or []) if s.get("encryptJobId")]
        return jobs, zd.get("totalCount")
    finally:
        try:
            pg.close()
        except Exception:
            pass
        close_all_pages()


def search(keywords, city="北京", pages=4, regions=None):
    """多关键词搜索并去重。keywords 可以是 str 或 list

    pages: 每个关键词翻几页（每页 15 条）。走 API 分页（URL 的 page 参数无效），
           单关键词实测可稳定翻到 20 页；投 30 个建议 pages=6~8。
    regions: 地域白名单（如 ["四川", "重庆"]）。省份级在 BOSS 上没有城市码，
             此时自动从「全国」搜索并按岗位 cityName 过滤；若全部是已知城市，
             则逐个城市码精确搜索，同样做白名单过滤。
    """
    if isinstance(keywords, str):
        keywords = [keywords]
    regions = parse_regions(regions)
    if regions and all(r in CITY and r != "全国" for r in regions):
        scopes = list(regions)
    elif regions:
        scopes = ["全国"]
    else:
        scopes = [city]

    all_jobs, seen = [], set()
    for scope in scopes:
        for kw in keywords:
            raw, total = search_api(kw, scope, pages=pages)
            added = 0
            for r in raw:
                j = _parse_job(r)
                if not j["id"] or j["id"] in seen:
                    continue
                seen.add(j["id"])
                j["keyword"] = kw
                all_jobs.append(j)
                added += 1
            log(f"[{kw}@{scope}] 拿到 {len(raw)} 条, 新增 {added}"
                + (f" (该词共 {total} 个岗位)" if total else ""))
            if not raw:
                log(f"  ! [{kw}@{scope}] 没拿到数据，可能触发风控或登录态失效")
            time.sleep(4.0)
    if regions:
        before = len(all_jobs)
        all_jobs = [j for j in all_jobs if in_regions(j.get("city"), regions)]
        log(f"地域白名单（{'/'.join(regions)}）：{before} → {len(all_jobs)} 个岗位")
    return all_jobs


# ---------------- JD 详情 ----------------
JD_JS = """(() => {
  const secs = [...document.querySelectorAll('.job-sec-text')].map(e => e.innerText.trim()).filter(Boolean);
  const t = s => { const e = document.querySelector(s); return e ? e.innerText.trim() : null; };
  const tags = [...document.querySelectorAll('.job-keyword-list li, .job-tags span')]
                 .map(e => e.innerText.trim()).filter(Boolean);
  return {
    jd_sections: secs,
    job_name: t('.job-banner .name h1') || t('h1'),
    salary: t('.job-banner .salary'),
    address: t('.job-address .text') || t('.location-address'),
    tags: tags,
    hr_name: t('.job-boss-info .name'),
    hr_title: t('.job-boss-info .gray'),
    company: t('.company-info .company-name') || t('.sider-company .name'),
    company_info: t('.sider-company .company-info') || t('.company-info'),
  };
})()"""


def job_detail(job, tries=2):
    """打开岗位详情页抓完整 JD"""
    for attempt in range(tries):
        pg = tid = None
        try:
            pg, tid = open_and_attach(job["url"], network=False, settle=3.5)
            # 等 JD 出现
            for _ in range(15):
                n = evaluate_retry(pg, "document.querySelectorAll('.job-sec-text').length", tries=1)
                if n:
                    break
                time.sleep(0.8)
            info = evaluate_retry(pg, JD_JS)
            job = dict(job)
            secs = info.get("jd_sections") or []
            job["jd_desc"] = "\n\n".join(secs)
            job["jd_sections"] = secs
            for src, dst in [("job_name", "title"), ("salary", "salary"), ("address", "address")]:
                v = info.get(src)
                if v:
                    job[dst] = v
            if info.get("tags"):
                job["tags"] = info["tags"]
            if info.get("hr_name"):
                job["boss"] = info["hr_name"]
            if info.get("hr_title"):
                job["boss_title"] = info["hr_title"]
            job["jd_done"] = bool(job["jd_desc"])
            return job
        except Exception as e:
            log(f"  JD 第{attempt+1}次失败: {str(e)[:60]}")
            time.sleep(2)
        finally:
            if pg:
                try:
                    pg.close()
                except Exception:
                    pass
            close_all_pages()
    job = dict(job)
    job["jd_done"] = False
    return job


# ---------------- 投递 ----------------
GREET_JS = """(() => {
  const sels = ['.btn-startchat', '.op-btn-chat', '.btn.btn-startchat', 'a[ka*=startchat]', '.job-op .btn'];
  for (const s of sels) {
    for (const e of document.querySelectorAll(s)) {
      if (e.offsetParent !== null) { e.click(); return s; }
    }
  }
  return null;
})()"""


def greet(job, dry_run=False):
    """对岗位发起沟通（点'立即沟通'）。返回 (ok, info)

    注意：点完只会在当前页弹一个"已发送"确认框，不会跳到聊天页。
    想要发定制打招呼语，得等会话生成后用 chat_send_to() 补一条。
    """
    pg = None
    try:
        pg, _ = open_and_attach(job["url"], network=False, settle=3.5)
        for _ in range(10):
            has = evaluate_retry(pg, "document.querySelectorAll('.btn-startchat, .op-btn-chat').length", tries=1)
            if has:
                break
            time.sleep(0.8)
        if dry_run:
            btn = evaluate_retry(pg, """(() => {
                const e = document.querySelector('.btn-startchat, .op-btn-chat');
                return e ? e.innerText.trim() : null;
            })()""", tries=1)
            return True, f"[dry-run] 按钮存在: {btn!r}"
        clicked = evaluate_retry(pg, GREET_JS, tries=1)
        if not clicked:
            return False, "没找到'立即沟通'按钮（可能已沟通过/岗位下线）"
        time.sleep(2.5)
        # 若弹出发送确认/打招呼弹窗，点确认
        confirmed = evaluate_retry(pg, """(() => {
            const sels = ['.btn-sure', '.dialog-footer .btn-sure', '.greet-boss-dialog .btn-sure',
                          '.dialog-container .btn-sure', 'button:not([disabled]).btn-sure'];
            for (const s of sels) {
                for (const e of document.querySelectorAll(s)) {
                    if (e.offsetParent !== null) { e.click(); return s; }
                }
            }
            return null;
        })()""", tries=1)
        time.sleep(1.5)
        info = f"已点沟通({clicked})" + (f" + 确认({confirmed})" if confirmed else "")
        return True, info
    except Exception as e:
        return False, f"异常: {str(e)[:80]}"
    finally:
        # 不要在这里 pg.close()：当前页可能就是唯一标签页，关掉会让整个
        # Chrome 进程退出，触发「CDP 未就绪，自动拉起 Chrome」的反复重启。
        # close_all_pages() 已保证至少留一个 page，由它统一清理即可。
        close_all_pages()


# ---------------- 会话 ----------------
CHAT_URL = "https://www.zhipin.com/web/geek/chat"

READ_CHAT_JS = r"""(() => {
  const items = [...document.querySelectorAll('.message-item')].map(e => {
    const st = e.querySelector('.message-status');
    const isMine = !!(st && (st.innerText || '').indexOf('送达') >= 0) ||
                   /item-myself|myself|right/.test((e.className || '').toString());
    const body = e.querySelector('.message-content') || e;
    let text = (body.innerText || '').trim();
    text = text.replace(/^\[?(送达|已读|未读)\]?\s*/, '');
    return {mine: isMine, text: text.slice(0, 500)};
  }).filter(m => m.text);
  // 当前会话对象（左侧选中项）
  const cur = document.querySelector('.friend-content.cur, .chat-user.cur, .chat-user');
  return {
    peer: cur ? (cur.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 80) : null,
    messages: items,
  };
})()"""

CONV_LIST_JS = r"""(() => {
  const out = [];
  document.querySelectorAll('.friend-content').forEach((e, i) => {
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    if (t) out.push({idx: i, text: t.slice(0, 200)});
  });
  return out;
})()"""

def list_conversations(pg=None):
    """左侧会话列表"""
    own = pg is None
    if own:
        pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
    try:
        return evaluate_retry(pg, CONV_LIST_JS) or []
    except Exception as e:
        log("读会话列表失败:", str(e)[:60])
        return []
    finally:
        if own:
            pg.close()
            close_all_pages()


OPEN_CONV_TMPL = r"""(() => {
  const els = document.querySelectorAll('.friend-content');
  const e = els[%d];
  if (!e) return null;
  e.click();
  return (e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
})()"""


def open_conversation(idx=0, pg=None):
    """点开第 idx 个会话，返回 peer 名"""
    own = pg is None
    if own:
        pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
    try:
        peer = evaluate_retry(pg, OPEN_CONV_TMPL % idx, tries=1)
        time.sleep(3)
        return peer
    finally:
        if own:
            pg.close()
            close_all_pages()


def read_current_chat(pg=None):
    """读当前打开的会话消息"""
    own = pg is None
    if own:
        pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
    try:
        return evaluate_retry(pg, READ_CHAT_JS) or {"peer": None, "messages": []}
    except Exception as e:
        log("读消息失败:", str(e)[:60])
        return {"peer": None, "messages": []}
    finally:
        if own:
            pg.close()
            close_all_pages()


# 输入框状态：文字 + 发送按钮是否可用
INPUT_STATE_JS = r"""(() => {
  const el = document.querySelector('.chat-input[contenteditable="true"], div.chat-input');
  if (!el) return {err: 'no input'};
  const btn = document.querySelector('button.btn-send, .btn-send');
  const b = btn ? btn.getBoundingClientRect() : null;
  return {
    text: (el.innerText || '').trim(),
    hasBtn: !!btn,
    btnDisabled: btn ? (btn.className || '').indexOf('disabled') >= 0 : null,
    btnRect: b ? {x: b.x + b.width / 2, y: b.y + b.height / 2, w: b.width, h: b.height} : null,
  };
})()"""


def _clear_input(pg):
    """全选 + 退格清空输入框（走真实按键，Vue 才会响应）"""
    for t in ("keyDown", "keyUp"):
        pg.send("Input.dispatchKeyEvent", {
            "type": t, "key": "a", "code": "KeyA",
            "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 0,
            "modifiers": 4,   # Meta (macOS Cmd+A)
        })
    time.sleep(0.15)
    for t in ("keyDown", "keyUp"):
        pg.send("Input.dispatchKeyEvent", {
            "type": t, "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8,
        })
    time.sleep(0.15)


def send_message(text, pg=None, verify=True):
    """往当前会话发一条消息。

    关键点（踩过坑）：不能用 execCommand / innerText 赋值 —— Boss 的 Vue 组件
    收不到 input 事件，`btn-send` 的 disabled 类不会解除，消息发不出去。
    必须走 CDP 原生输入：真实鼠标点焦点 → Input.insertText → 真实鼠标点发送。
    """
    own = pg is None
    if own:
        pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
    try:
        # 最多重试 3 次：点同意简历请求后弹窗可能遮住输入框，需要等弹窗消失再点
        for attempt in range(3):
            try:
                # 1. 真实鼠标点输入框拿焦点
                if not pg.click_selector('.chat-input[contenteditable="true"], div.chat-input'):
                    if attempt < 2:
                        time.sleep(1.5)
                        continue
                    return {"ok": False, "err": "no input box"}
                time.sleep(0.4)
                _clear_input(pg)

                # 2. 原生插入文字 —— 会触发真实 input 事件，Vue 响应式生效
                pg.send("Input.insertText", {"text": text})
                time.sleep(0.8)

                st = pg.evaluate(INPUT_STATE_JS) or {}
                if st.get("err"):
                    if attempt < 2:
                        time.sleep(1.5)
                        continue
                    return {"ok": False, "err": st["err"]}
                typed = st.get("text") or ""
                if text[:6] not in typed:
                    if attempt < 2:
                        time.sleep(1.5)
                        continue
                    return {"ok": False, "err": "text not in input", "typed": typed[:60]}
                if not st.get("hasBtn"):
                    return {"ok": False, "err": "no send btn", "typed": typed[:60]}
                if st.get("btnDisabled"):
                    return {"ok": False, "err": "send btn still disabled", "typed": typed[:60]}

                # 3. 真实鼠标点发送按钮
                r = st["btnRect"]
                if r["w"] < 1:
                    return {"ok": False, "err": "send btn invisible", "typed": typed[:60]}
                pg.click_xy(r["x"], r["y"])
                time.sleep(1.8)

                if verify:
                    chat = read_current_chat(pg)
                    msgs = chat.get("messages") or []
                    if msgs and msgs[-1].get("mine") and text[:6] in msgs[-1].get("text", ""):
                        return {"ok": True, "typed": typed[:80]}
                    # 发送后输入框应已清空
                    st2 = pg.evaluate(INPUT_STATE_JS) or {}
                    if not (st2.get("text") or "").strip():
                        return {"ok": True, "typed": typed[:80], "note": "input cleared"}
                    return {"ok": False, "err": "clicked but not sent", "typed": typed[:60]}
                return {"ok": True, "typed": typed[:80]}
            except Exception as e:
                if attempt < 2:
                    time.sleep(1.5)
                    continue
                return {"ok": False, "err": str(e)[:80]}
        return {"ok": False, "err": "retries exhausted"}
    finally:
        if own:
            pg.close()
            close_all_pages()


def list_chats():
    """兼容旧接口：返回会话文本列表"""
    return [c["text"] for c in list_conversations()]


def chat_send_to(keyword, text, pg=None, reload_tries=2):
    """在聊天页把消息发给"名称含 keyword"的会话（用于投递后补一条定制打招呼语）

    必须先投递（greet）让会话生成，再来这里发 —— 全新岗位点'立即沟通'后
    页面只弹一个"已发送"的确认框，不会跳到聊天页。
    """
    own = pg is None
    if own:
        pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
    try:
        for attempt in range(reload_tries + 1):
            # Chrome 掉线/重启后旧 target 会失效，_reconnect 会连回死 target 报
            # "No such target id"，这里遇到连接异常就丢弃旧 pg，走 open_and_attach 自愈重拉。
            try:
                convs = list_conversations(pg) or []
            except Exception as e:
                if attempt < reload_tries:
                    log(f"读会话列表异常({str(e)[:40]})，重建页面重试")
                    try:
                        pg.close()
                    except Exception:
                        pass
                    pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
                    continue
                return {"ok": False, "err": f"read convs failed: {str(e)[:60]}"}
            hit = next((c for c in convs if keyword and keyword in c["text"]), None)
            if hit:
                open_conversation(hit["idx"], pg)
                time.sleep(1.5)
                return send_message(text, pg)
            if attempt < reload_tries:
                log(f"会话列表里没找到「{keyword}」，刷新一次")
                try:
                    pg.navigate(CHAT_URL)
                except Exception as e:
                    try:
                        pg.close()
                    except Exception:
                        pass
                    pg, _ = open_and_attach(CHAT_URL, network=False, settle=6)
                time.sleep(5)
        return {"ok": False, "err": f"no conversation matching {keyword!r}"}
    finally:
        if own:
            try:
                pg.close()
            except Exception:
                pass
            close_all_pages()


# ---------------- HR 主动要附件简历 ----------------
# Boss 会在聊天里插一条 tip bar：「我想要一份您的附件简历，您是否同意　拒绝　同意」
# 点「同意」会调 POST /wapi/zpchat/exchange/testAccept，成功后 HR 就能下载你的附件简历。
RESUME_REQ_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const bars = [...document.querySelectorAll('.message-tip-bar, .message-item')]
    .filter(e => e.offsetParent !== null);
  const bar = [...bars].reverse().find(e => /附件简历/.test(clean(e.innerText)) && /同意/.test(clean(e.innerText)));
  if (!bar) return {found: false};
  const btn = [...bar.querySelectorAll('.btn-agree')].find(e => e.offsetParent !== null);
  if (!btn) return {found: true, btn: false, text: clean(bar.innerText).slice(0, 100)};
  btn.scrollIntoView({block: 'center', behavior: 'instant'});
  const r = btn.getBoundingClientRect();
  return {found: true, btn: true, x: Math.round(r.x + r.width / 2),
          y: Math.round(r.y + r.height / 2), text: clean(bar.innerText).slice(0, 100)};
})()"""


def accept_resume_request(pg):
    """当前会话里若有「要附件简历」的请求，点同意。

    返回 {found, ok, code, note}。found=False 表示这个会话没有该请求。
    """
    try:
        info = pg.evaluate(RESUME_REQ_JS) or {}
    except Exception as e:
        return {"found": False, "ok": False, "note": str(e)[:60]}
    if not info.get("found"):
        return {"found": False, "ok": False, "note": "无简历请求"}
    if not info.get("btn"):
        # 按钮已经没了 = 之前处理过（同意/拒绝都算），不要重复点
        return {"found": True, "ok": True, "already": True,
                "note": "已处理过：" + info.get("text", "")[:50]}

    pg.clear_network() if hasattr(pg, "clear_network") else None
    # 真实鼠标点击（span 上的 Vue 事件用 JS click 也行，但真点更稳）
    pg.click_xy(info["x"], info["y"])
    time.sleep(3)

    code = None
    rid = None
    try:
        rid = pg.wait_response("exchange/testAccept", timeout=8)
    except Exception:
        rid = None
    if rid:
        try:
            body = json.loads(pg.get_body(rid))
            code = body.get("code")
        except Exception:
            code = None
    # 按钮消失 = 已处理
    still = pg.evaluate(RESUME_REQ_JS) or {}
    gone = not (still.get("found") and still.get("btn"))
    ok = (code == 0) or gone
    return {"found": True, "ok": ok, "code": code, "button_gone": gone,
            "note": info.get("text", "")[:60]}


def send_resume_by_toolbar(pg):
    """兜底：点聊天工具条上的「发简历」，把附件简历直接发给当前 HR"""
    r = pg.evaluate(r"""(() => {
      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
      const el = [...document.querySelectorAll('.message-controls *')]
        .filter(e => e.offsetParent !== null && e.children.length === 0)
        .find(e => clean(e.innerText) === '发简历');
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
    })()""")
    if not r:
        return {"ok": False, "err": "no 发简历 button"}
    pg.click_xy(r["x"], r["y"])
    time.sleep(2)
    # 可能弹确认
    done = pg.evaluate(r"""(() => {
      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
      const b = [...document.querySelectorAll('.dialog-wrap button, .dialog-wrap .btn, .dialog-container button, .dialog-container .btn, .popover .btn')]
        .filter(e => e.offsetParent !== null)
        .find(e => /^(发送|确定|确认|发送简历)$/.test(clean(e.innerText)));
      if (b) { b.click(); return clean(b.innerText); }
      return null;
    })()""")
    return {"ok": True, "confirm": done}


# ---------------- 存储 ----------------
def save_jobs(jobs, fname="jobs.jsonl"):
    path = os.path.join(DATA, fname)
    with open(path, "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    log(f"已保存 {len(jobs)} 个岗位 -> {path}")
    return path


def load_jobs(fname="jobs.jsonl"):
    path = os.path.join(DATA, fname)
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def refresh_state():
    """把浏览器当前 cookie 存成 storage_state（备份/排障用）"""
    pg = None
    try:
        pg, _ = open_and_attach("https://www.zhipin.com/", network=False, settle=3)
        cks = pg.cookies()
        out = {"cookies": [{
            "name": c["name"], "value": c["value"], "domain": c["domain"],
            "path": c.get("path", "/"), "expires": c.get("expires", -1),
            "httpOnly": c.get("httpOnly", False), "secure": c.get("secure", False),
            "sameSite": c.get("sameSite", "Lax"),
        } for c in cks], "origins": []}
        # 登录态是「这个人」的，按 profile 分开放；岗位池才是共享的
        path = active_profile().pdata("boss_state.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        log(f"已刷新登录态 ({len(cks)} cookies)")
        return True
    except Exception as e:
        log("刷新登录态失败:", str(e)[:60])
        return False
    finally:
        # 不要在这里 pg.close()：当前页可能就是唯一标签页，关掉会让整个
        # Chrome 进程退出，触发「CDP 未就绪，自动拉起 Chrome」的反复重启。
        # close_all_pages() 已保证至少留一个 page，由它统一清理即可。
        close_all_pages()
