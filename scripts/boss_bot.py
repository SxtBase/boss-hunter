"""
Boss 直聘自动化工具 —— 核心引擎

子命令:
  login      有头浏览器打开 Boss 网页版，扫码登录，保存 storage_state(Cookie)
  search     按关键词/城市/筛选搜索岗位，抓取岗位列表(JD链接/薪酬/公司)
  jobs       逐个打开岗位详情页，抓取完整 JD(职责/要求/公司/地点/经验/学历)
  resume     读取 profile.json + 指定岗位 JD，生成定制简历文本(按JD突出相关经验)
  apply      对匹配岗位执行"打招呼/直接沟通"投递(保存对话)
  chat       进入与招聘者的对话，读取消息、按策略回复，推进到"约线下面试"
  list       列出已抓取/已投递/已约面试的岗位
  export     导出面试排期表 (Markdown / xlsx 由 schedule 模块处理)

设计原则:
  - storage_state 持久化登录态，一次扫码长期复用
  - 抓取到的所有岗位存到 data/jobs.jsonl (增量)
  - 对话/面试存到 data/chat.jsonl 与 data/interviews.json
  - 所有网络操作带重试与超时，失败不中断整批
  - 随机延时模拟人工，降低被反爬识别概率
"""
from __future__ import annotations
import argparse, json, os, re, sys, time, random, datetime as dt, hashlib

BASE = os.path.dirname(os.path.abspath(__file__))          # .../boss-hunter
DATA = os.path.normpath(os.path.join(BASE, "..", "data")) # .../data
os.makedirs(DATA, exist_ok=True)
J = lambda *p: os.path.join(DATA, *p)

JOBS_FILE  = J("jobs.jsonl")
CHAT_FILE  = J("chat.jsonl")
INTERVIEWS = J("interviews.json")
STATE_FILE = J("boss_state.json")   # storage_state (cookies+localStorage)，放 data 下避免误删
PROFILE    = J("profile.json")

def log(*a): print(f"[{dt.datetime.now().strftime('%H:%M:%S')}]", *a, flush=True)

def load_profile():
    with open(PROFILE, encoding="utf-8") as f: return json.load(f)

def load_jobs():
    out=[]
    if os.path.exists(JOBS_FILE):
        for line in open(JOBS_FILE, encoding="utf-8"):
            line=line.strip()
            if line:
                try: out.append(json.loads(line))
                except: pass
    return out

def save_job(job):
    """append to jobs.jsonl, dedup by job_id"""
    jobs=[j for j in load_jobs() if j.get("id")!=job.get("id")]
    job.setdefault("applied", False)
    job.setdefault("chat_stage", "none")
    job.setdefault("interview", None)
    job["scraped_at"]=job.get("scraped_at") or dt.datetime.now().isoformat()
    with open(JOBS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(job, ensure_ascii=False)+"\n")
    return job

def upsert_job(job):
    """replace job with same id, else append"""
    keep=[j for j in load_jobs() if j.get("id")!=job.get("id")]
    keep.append(job)
    with open(JOBS_FILE, "w", encoding="utf-8") as f:
        for x in keep: f.write(json.dumps(x, ensure_ascii=False)+"\n")
    return job

# ---------- browser helpers ----------
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

def new_browser(headless=True, state=True):
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    if state and os.path.exists(STATE_FILE):
        browser = pw.chromium.launch(headless=headless, args=["--start-maximized"])
        ctx = browser.new_context(
            storage_state=STATE_FILE, user_agent=UA,
            viewport={"width":1440,"height":900}, locale="zh-CN")
    else:
        browser = pw.chromium.launch(headless=headless, args=["--start-maximized"])
        ctx = browser.new_context(user_agent=UA,
            viewport={"width":1440,"height":900}, locale="zh-CN")
    return pw, browser, ctx

def save_state(ctx):
    ctx.storage_state(path=STATE_FILE)
    log(f"已保存登录态 -> {STATE_FILE}")

def is_logged_in(page):
    """判断是否处于登录态。
    未登录/被风控时 Boss 会重定向到:
      - .../passport/.../verify.html?code=35  (安全验证)
      - .../web/user/login  或 登录弹层
    已登录则能看到 用户中心/我的/头像 等特征。"""
    try:
        # 先等导航稳定,避免 content() 在跳转中抛异常
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        url = page.url
        html = ""
        try:
            html = page.content()
        except Exception:
            html = ""
        # 明确的未登录/风控信号
        if any(k in url for k in ("verify.html", "/user/login", "passport", "code=35")):
            return False
        if "安全验证" in html or "可能存在异常访问" in html:
            return False
        if "/login" in url.lower():
            return False
        # 已登录特征
        if re.search(r"user-[\d]+|geek/resume|我的简历|您好", html):
            return True
        try:
            if page.locator(".header-user, .user-hover-wrap, [class*=user-name], .user-nav, .geek-resume").count() > 0:
                return True
        except Exception:
            pass
        # 默认:没被风控/没跳登录就视为已登录
        return True
    except Exception as e:
        log("is_logged_in 检测异常:", e)
        return False

def human_delay(lo=0.8, hi=2.2):
    time.sleep(random.uniform(lo, hi))

# ---------- 城市映射 (BOSS city 编码) ----------
CITY_MAP = {
    "北京": "101010100", "上海": "101020100", "广州": "101280100",
    "深圳": "101280600", "杭州": "101190100", "成都": "101270100",
    "南京": "101190400", "武汉": "101200100", "西安": "101110100",
    "苏州": "101190500", "天津": "101030100", "重庆": "101040200",
    "远程": "101020100", "全国": "0",
}

def search_url(keyword, city="北京", jobs=True, salary="", exp=""):
    """构造 Boss 搜索 URL。
    真实路径: /web/geek/jobs?query=XX&city=101010100 (注意带 s)。
    /web/geek/job 会重定向到 /web/geek/jobs, 直接用 jobs 更稳。"""
    kw = keyword.replace(" ", "%20")
    ccode = CITY_MAP.get(city, "0")
    url = f"https://www.zhipin.com/web/geek/jobs?query={kw}&city={ccode}"
    if jobs:
        url += "&workExperience=-1&salary=-1&degree=-1"
    return url

def cmd_login(args):
    """有头浏览器打开 Boss 登录页，等用户扫码，保存 storage_state。
    Boss 登录流程: 右上角'登录'->弹二维码(手机Boss App扫)。登录成功后自动跳首页。"""
    from playwright.sync_api import sync_playwright
    pw, browser, ctx = new_browser(headless=not args.headed, state=False)
    page = ctx.new_page()
    try:
        page.goto("https://www.zhipin.com/", timeout=60000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        # 若已登录态(复用旧 state),直接保存返回
        if is_logged_in(page):
            save_state(ctx)
            log("已处于登录态,直接复用。可继续 search。")
            return
        # 若被风控(安全验证页),点"点击按钮进行验证"弹出验证码
        if "verify.html" in page.url or "安全验证" in (page.content() or ""):
            log("检测到安全验证页,尝试点验证按钮...")
            for vsel in ["text=点击按钮进行验证", "button:has-text('验证')",
                         ".verify-btn", "[class*=verify-btn]", "a:has-text('验证')"]:
                try:
                    vb = page.query_selector(vsel)
                    if vb and vb.is_visible():
                        vb.click(); log("  已点验证按钮,请在窗口里完成滑块/点选验证")
                        page.wait_for_timeout(2000)
                        break
                except Exception:
                    continue
            # 验证后通常会跳到登录页,点登录按钮
            for sel in [".header-login a", "a:has-text('登录')", "button:has-text('登录')",
                         ".btn-login", "[class*=login-btn]", "a:has-text('扫码登录')"]:
                try:
                    b = page.query_selector(sel)
                    if b and b.is_visible():
                        b.click(); log("  已点登录按钮")
                        break
                except Exception:
                    continue
        # 未登录: 点击登录按钮,弹出二维码弹层
        clicked_login = False
        for sel in [".header-login a", "a:has-text('登录')", "button:has-text('登录')",
                     ".user-register .btn-login", "a[role=button]:has-text('登录')",
                     ".btn-login", "[class*=login-btn]", "a:has-text('扫码登录')"]:
            try:
                b = page.query_selector(sel)
                if b and b.is_visible():
                    b.click(); clicked_login = True; break
            except Exception:
                continue
        if not clicked_login:
            # 兜底:直接跳登录页
            page.goto("https://www.zhipin.com/web/user/login", timeout=40000,
                      wait_until="domcontentloaded")
        # 显式等待二维码弹层 + canvas 渲染(最多 15 秒)
        qr_ready = False
        for _ in range(15):
            try:
                for qsel in [".qr-code img", ".login-qr img", "canvas",
                             "img[src*=qr]", ".code-img", "[class*=qr-code]"]:
                    if page.query_selector(qsel):
                        qr_ready = True; break
            except Exception:
                pass
            if qr_ready: break
            time.sleep(1)
        page.wait_for_timeout(1500)  # 给 canvas 渲染留时间
        log("登录窗口已打开" + ("，二维码就绪" if qr_ready else "（二维码可能还没出来，请在窗口里手动点'登录'）"))
        log(">>> 若窗口显示'安全验证',请先点蓝色'点击按钮进行验证'完成滑块/点选,再登录 <<<")
        log(">>> 完成验证/扫码后窗口保持 5 分钟 <<<")
        # 轮询等待登录成功,最多 300 秒
        logged = False
        probe_url = search_url("AI 产品经理", "北京")
        for i in range(60):
            time.sleep(5)
            try:
                # 主动探测:访问岗位列表页,Boss 会回调,用 is_logged_in 检测
                page.goto(probe_url, timeout=25000, wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                if is_logged_in(page):
                    logged = True; break
            except Exception:
                pass
            if i % 10 == 0:
                log(f"  等待登录中... {i*5}s (窗口仍开着,完成验证/扫码即可)")
        if logged:
            save_state(ctx)
            log("登录成功! 登录态已保存,后续 search/jobs/apply 会自动复用。")
        else:
            log("超时未检测到登录。如已扫码成功,请重新运行 login 再试。")
    finally:
        # 有头模式下留窗口一会儿让用户看到
        if args.headed:
            try: browser.close()
            except: pass
        browser.close(); pw.stop()

def _grab_job_cards(page):
    """从搜索结果列表页抓岗位卡片，返回列表。
    Boss 卡片选择器(经验证稳定的结构):
      li .job-card-container 内含:
        .job-name a[href]  -> 职位名 + 详情链接
        .boss-name         -> 招聘者
        .company-name      -> 公司
        .company-scale / .company-industry
        .job-salary        -> 薪酬
        .job-location / .company-location
        .job-exp / .job-education  -> 经验 / 学历
        [data-attribute="jobId"] 或 a[href*=/job/xxx] -> job_id
    返回 dict 列表，每项含可解析到的字段。"""
    cards = []
    # 多个候选选择器，按优先级尝试（应对 Boss 改版）
    for sel in [
        "li.job-card-wrapper", "li.job-card-container",
        ".job-card-container", "li[class*=job-card]",
        ".search-job-result__list li",
    ]:
        try:
            els = page.query_selector_all(sel)
            if els:
                for c in els:
                    job = _parse_card(c)
                    if job.get("title"):
                        cards.append(job)
                if cards:
                    return cards
        except Exception:
            continue
    return cards

def _parse_card(c):
    job = {"id": None, "title": None, "company": None, "salary": None,
           "location": None, "exp": None, "degree": None, "url": None,
           "boss": None}
    def txt(sel):
        try:
            e = c.query_selector(sel)
            if e:
                t = (e.inner_text() or "").strip()
                return t
        except Exception:
            pass
        return None
    # 标题 + 链接
    a = None
    for a_sel in [".job-name a", "a.job-name", "a[href*=/web/geek/job_detail]",
                  ".job-title a", "h3 a"]:
        a = c.query_selector(a_sel)
        if a: break
    if a:
        job["title"] = (a.inner_text() or "").strip()
        href = a.get_attribute("href") or ""
        if href:
            job["url"] = href if href.startswith("http") else "https://www.zhipin.com"+href
            m = re.search(r"/job/([0-9a-zA-Z]+)\.htm", href)
            if m: job["id"] = m.group(1)
    if not job["id"]:
        m2 = c.get_attribute("data-attribute") or c.get_attribute("data-jobid") or ""
        if m2: job["id"] = m2
    job["company"] = txt(".company-name") or txt(".boss-info .company-name")
    job["salary"]   = txt(".job-salary") or txt(".salary")
    job["location"] = txt(".job-location") or txt(".company-location")
    job["exp"]      = txt(".job-exp") or txt(".exp")
    job["degree"]   = txt(".job-education") or txt(".edu")
    job["boss"]     = txt(".boss-name") or txt(".name")
    return job

def _handle_verify(page, headed=False):
    """检测并尝试通过安全验证页。返回 True 表示已通过(或无验证)。
    Boss 安全验证: 点'点击按钮进行验证' -> 弹滑块/点选(人工完成)。
    有头模式下用户可手动完成; 无头模式只点按钮, 可能仍失败。"""
    if "verify.html" not in page.url and "security.html" not in page.url:
        return True
    # 先点验证按钮
    for vsel in ["text=点击按钮进行验证", "button:has-text('验证')",
                 ".verify-btn", "[class*=verify-btn]", "a:has-text('验证')",
                 ".btn-verify"]:
        try:
            vb = page.query_selector(vsel)
            if vb and vb.is_visible():
                vb.click()
                break
        except Exception:
            continue
    # 有头模式: 给用户充足时间手动完成滑块(最多90秒)
    wait_rounds = 30 if headed else 8
    if headed:
        log("  >>> 请在弹出的浏览器窗口里手动完成滑块/点选验证 (最多等90秒) <<<")
    for _ in range(wait_rounds):
        page.wait_for_timeout(3000)
        if "verify.html" not in page.url and "security.html" not in page.url:
            log("  验证通过!")
            return True
    # 兜底: 验证后通常跳登录页或回调, 跳回目标页
    return True

def cmd_search(args):
    kw = args.keyword
    city = args.city or "北京"
    max_pages = args.pages or 3
    from playwright.sync_api import sync_playwright
    pw, browser, ctx = new_browser(headless=not args.headed)
    page = ctx.new_page()
    all_jobs = []
    try:
        for pi in range(1, max_pages+1):
            if pi > 1:
                # 翻页: 点下一页按钮或改页码
                try:
                    nxt = page.query_selector(".job-pager button.next:not(.disabled)")
                    if nxt:
                        nxt.click(); human_delay(1.5, 3)
                    else:
                        break
                except Exception:
                    break
            url = search_url(kw, city)
            if pi > 1:
                url = url + f"&page={pi}"
            page.goto(url, timeout=40000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            # 风控处理: 遇安全验证先过
            if "verify.html" in page.url or "security.html" in page.url:
                if args.headed:
                    _handle_verify(page, headed=True)
                    page.wait_for_timeout(2000)
                else:
                    log(f"第{pi}页: 遇安全验证(headless无法自动过), 停止。可用 --headed 跑。")
                    break
            # 登录检测
            if not is_logged_in(page):
                log(f"第{pi}页: 未登录，停止搜索 (请先跑 login)")
                break
            try:
                page.wait_for_selector(".job-card-container, li[class*=job-card]", timeout=8000)
            except Exception:
                pass
            cards = _grab_job_cards(page)
            log(f"第{pi}页: 抓到 {len(cards)} 个岗位")
            for c in cards:
                all_jobs.append(c)
            human_delay(3, 6)
    finally:
        browser.close(); pw.stop()
    # 入库
    saved = 0
    for j in all_jobs:
        if not j.get("id"):
            continue
        existing = [x for x in load_jobs() if x.get("id")==j["id"]]
        if existing:
            upsert_job(existing[0]); continue
        save_job(j); saved += 1
    log(f"搜索完成: 抓到 {len(all_jobs)} 个, 新增入库 {saved} 个 -> {JOBS_FILE}")
    return all_jobs

# ---------- jobs: 抓取岗位详情(JD) ----------
def cmd_jobs(args):
    """逐个打开岗位详情页，抓完整 JD(职责/要求/公司/地点/经验/学历)"""
    jobs = load_jobs()
    # 只处理还没抓 JD 的
    todo = [j for j in jobs if not j.get("jd_desc")]
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        log("所有岗位都已有 JD 详情，无待抓取。可先跑 search。")
        return
    from playwright.sync_api import sync_playwright
    pw, browser, ctx = new_browser(headless=not args.headed)
    page = ctx.new_page()
    ok = 0
    try:
        for i, j in enumerate(todo, 1):
            url = j.get("url")
            if not url or not j.get("id"):
                continue
            try:
                page.goto(url, timeout=40000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                jd = _parse_job_detail(page, j)
                if jd:
                    # 合并回原 job 记录
                    merged = {**j, **{k:v for k,v in jd.items() if v}}
                    merged["jd_done"]=True
                    upsert_job(merged)
                    ok += 1
                    log(f"({i}/{len(todo)}) {j.get('company')} - {j.get('title')}  JD已抓, {len(merged.get('jd_desc',''))}字")
                else:
                    log(f"({i}/{len(todo)}) 详情页解析失败: {j.get('title')}")
                human_delay(2.5, 5)
            except Exception as e:
                log(f"({i}/{len(todo)}) 异常: {e}")
    finally:
        browser.close(); pw.stop()
    log(f"JD抓取完成: 成功 {ok}/{len(todo)}")

def _parse_job_detail(page, base):
    """从岗位详情页解析 JD。Boss 详情页结构:
       .job-detail-section / .job-sec-text  职责
       .job-detail .job-sec-text            要求
       含多个 .job-sec-text 区块"""
    d = dict(base)
    try:
        # 主内容区
        sec = None
        for sel in [".job-detail .job-sec-text", ".job-sec-text", ".job-detail-section",
                    ".geek-job .job-sec-text", ".job-description", "section.job-sec"]:
            sec = page.query_selector_all(sel)
            if sec: break
        texts = []
        if sec:
            for s in sec:
                t = (s.inner_text() or "").strip()
                if t: texts.append(t)
        d["jd_desc"] = "\n".join(texts)
        # 基本信息
        def gv(sel):
            try:
                e=page.query_selector(sel)
                return (e.inner_text() or "").strip() if e else None
            except: return None
        d["company"] = d.get("company") or gv(".company-info .name") or gv(".company-name")
        d["location"] = d.get("location") or gv(".job-addr") or gv(".company-address")
        d["exp"] = d.get("exp") or gv(".job-exp") or gv(".exp")
        d["degree"]= d.get("degree") or gv(".job-education") or gv(".edu")
        d["salary"] = d.get("salary") or gv(".job-salary") or gv(".salary")
        d["ind"] = gv(".company-industry") or gv(".industry")
        d["scale"] = gv(".company-scale") or gv(".scale")
        return d
    except Exception as e:
        log("  详情解析异常:", e)
        return None

# ---------- resume: 按 JD 定制简历 ----------
def cmd_resume(args):
    """读取 profile + 岗位 JD，生成定制简历文本。
    策略: 从 JD 抽取关键词 -> 从 profile 挑出高相关经历 -> 重排+改写摘要。"""
    prof = load_profile()
    jobs = load_jobs()
    if args.job_id:
        jobs = [j for j in jobs if j.get("id")==args.job_id]
    elif args.title:
        jobs = [j for j in jobs if (j.get("title") or "").find(args.title)>=0]
    else:
        jobs = [j for j in jobs if j.get("jd_desc")]
    if args.limit: jobs = jobs[:args.limit]
    if not jobs:
        log("没有可匹配的岗位(需先 search + jobs 抓到 JD)。")
        return
    import resume
    for j in jobs:
        try:
            text = resume.customize(prof, j)
            j["resume_text"]=text
            upsert_job(j)
            log(f"简历已定制: {j.get('company')}-{j.get('title')} ({len(text)}字)")
        except Exception as e:
            log(f"简历定制失败 {j.get('title')}: {e}")
