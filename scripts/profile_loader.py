"""多人员 profile 加载层

一个 profile = 一个人 + 一个 Boss 账号的全部可配置项：
  profiles/<slug>/
    profile.json   基本资料 / 求职偏好 / 打招呼语 / 自动回复话术 / 账号配置
    resume.json    简历素材（匹配点池 / 优势池 / 项目 / 技能）

切换方式（优先级从高到低）：
  1. 命令行 --profile <slug>
  2. 环境变量 BOSS_PROFILE=<slug>
  3. profiles/ 下只有一个人时自动选他
  4. 回落到 legacy：data/profile.json（老版本单用户布局）
"""
from __future__ import annotations

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PROFILES_DIR = os.path.join(ROOT, "profiles")
LEGACY_PROFILE = os.path.join(ROOT, "data", "profile.json")

ENV_KEY = "BOSS_PROFILE"

# 属于「某个人」的数据文件（要跟着 profile 走）。
# 不在这里的（jobs.jsonl / scored.jsonl / job_*.json）是跨人员共享的 JD 池。
PERSONAL_FILES = [
    "applied.json", "conversation_status.json", "resume_versions.json",
    "interviews.json", "ledger.json", "chats.json", "replies.json",
    "resume_backup.json", "boss_state.json", "user_cookies.json",
]


class ProfileError(Exception):
    pass


def _read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def list_profiles():
    """返回 [slug, ...]，跳过 _template 和隐藏目录"""
    if not os.path.isdir(PROFILES_DIR):
        return []
    out = []
    for name in sorted(os.listdir(PROFILES_DIR)):
        if name.startswith(("_", ".")):
            continue
        if os.path.isfile(os.path.join(PROFILES_DIR, name, "profile.json")):
            out.append(name)
    return out


def resolve_slug(cli_slug=None):
    """按优先级决定用哪个 profile"""
    if cli_slug:
        return cli_slug
    env = os.environ.get(ENV_KEY)
    if env:
        return env.strip()
    found = list_profiles()
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise ProfileError(
            f"profiles/ 下有多个人员（{', '.join(found)}），"
            f"请用 --profile <slug> 或环境变量 {ENV_KEY} 指定")
    return None      # 走 legacy


class Profile:
    """一个人员的全部配置。属性访问 + 兜底默认值。"""

    def __init__(self, slug, data, resume, base_dir, legacy=False):
        self.slug = slug
        self.dir = base_dir
        self.data = data or {}
        self.resume_data = resume or {}
        # 老版本单用户布局（数据直接躺在 data/ 根下）才需要惰性迁移。
        # 新建的 profile 绝不能迁移，否则会继承上一个人的投递记录。
        self.legacy = legacy

    # ---------- 基本资料 ----------
    @property
    def basic(self):
        return self.data.get("basic") or {}

    @property
    def name(self):
        return self.basic.get("name") or "候选人"

    @property
    def title(self):
        return self.basic.get("title") or "产品经理"

    @property
    def city(self):
        return (self.data.get("job") or {}).get("city") or self.basic.get("city") or "北京"

    @property
    def regions(self):
        """地域白名单：优先 job.region_allow，其次从 job.city 解析。"""
        job = self.data.get("job") or {}
        raw = job.get("region_allow")
        if raw is None:
            raw = self.city
        try:
            import boss_cdp as B
            return B.parse_regions(raw)
        except Exception:
            return []

    @property
    def city_label(self):
        """用于 HR 回复话术的自然城市表述（多地区时避免「我在四川,重庆」）。"""
        label = (self.data.get("reply") or {}).get("city_label")
        if label:
            return label
        return "/".join(self.regions) + "地区" if self.regions else self.city

    # ---------- 求职偏好 ----------
    @property
    def job(self):
        return self.data.get("job") or {}

    @property
    def keywords(self):
        kw = self.job.get("keywords")
        if kw:
            return kw
        return ["产品经理"]

    @property
    def company_block(self):
        return self.job.get("company_block") or []

    @property
    def title_good(self):
        return self.job.get("title_good") or ["产品经理", "项目经理"]

    @property
    def title_bad(self):
        return self.job.get("title_bad") or ["销售", "实习", "兼职"]

    # ---------- 账号 ----------
    @property
    def account(self):
        return self.data.get("account") or {}

    @property
    def chrome_profile_dir(self):
        """Chrome 用户数据目录（相对项目根目录或绝对路径）"""
        d = self.account.get("chrome_profile_dir") or ".boss_profile"
        return d if os.path.isabs(d) else os.path.join(ROOT, d)

    @property
    def cdp_port(self):
        return int(self.account.get("cdp_port") or 9222)

    # ---------- 话术 ----------
    @property
    def greeting(self):
        return self.data.get("greeting") or {}

    @property
    def reply(self):
        return self.data.get("reply") or {}

    # ---------- 简历素材 ----------
    @property
    def resume(self):
        return self.resume_data

    @property
    def delivery(self):
        """附件简历投递策略（池子上限 3 份，靠轮换维护定制位）"""
        d = self.data.get("delivery") or {}
        return {
            "auto_send": d.get("auto_send", "on_reply"),   # off / on_reply / always
            "pool_policy": d.get("pool_policy", "own"),    # own / oldest / off
            "max_per_run": int(d.get("max_per_run", 3)),
        }

    def resume_basic(self):
        """简历里的基本信息，优先用 resume.json 的，否则回落 profile.json"""
        return {**self.basic, **(self.resume_data.get("basic") or {})}

    # ---------- 输出目录 ----------
    def out_dir(self, *parts):
        """每个人员单独的产出目录，避免互相覆盖"""
        path = os.path.join(ROOT, "outputs", self.slug, *parts)
        os.makedirs(os.path.dirname(path) if os.path.splitext(path)[1] else path,
                    exist_ok=True)
        return path

    def data_dir(self):
        """这个人的数据目录 data/<slug>/（自动建）"""
        d = os.path.join(ROOT, "data", self.slug)
        os.makedirs(d, exist_ok=True)
        return d

    def pdata(self, name):
        """个人数据文件路径（投递记录 / 会话状态 / 简历版本…）

        通用缓存（jobs.jsonl、scored.jsonl 这些 JD 池）不放这里，跨人员复用。
        老版本把个人数据放在 data/ 根下，首次访问时惰性迁移到 data/<slug>/，
        这样老数据不会丢，读写也不会分裂成两份。
        """
        new = os.path.join(ROOT, "data", self.slug, name)
        old = os.path.join(ROOT, "data", name)
        if self.legacy and not os.path.exists(new) and os.path.exists(old):
            os.makedirs(os.path.dirname(new), exist_ok=True)
            try:
                if os.path.isdir(old):
                    shutil.copytree(old, new, dirs_exist_ok=True)
                else:
                    shutil.copy2(old, new)
            except Exception:
                return old          # 迁移失败就用老路径，别让主流程挂
        os.makedirs(os.path.dirname(new), exist_ok=True)
        return new

    def shared_data(self, name):
        """跨人员共享的缓存（JD 池 / 搜索结果）"""
        os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
        return os.path.join(ROOT, "data", name)


def load(cli_slug=None):
    """加载 profile。找不到时抛 ProfileError，调用方给出明确指引。"""
    slug = resolve_slug(cli_slug)

    if slug is None:
        # legacy 单用户布局
        if os.path.exists(LEGACY_PROFILE):
            data = _read_json(LEGACY_PROFILE, {})
            legacy_resume = os.path.join(ROOT, "data", "resume_content.json")
            return Profile("default", data, _read_json(legacy_resume, {}), ROOT, legacy=True)
        raise ProfileError(
            "没有找到任何 profile。\n"
            "  新建一个：python setup_profile.py\n"
            f"  或用老版本布局：把画像放到 {LEGACY_PROFILE}")

    base = os.path.join(PROFILES_DIR, slug)
    pf = os.path.join(base, "profile.json")
    if not os.path.exists(pf):
        avail = list_profiles()
        raise ProfileError(
            f"profile 「{slug}」不存在（缺少 {pf}）。"
            + (f"\n  现有：{', '.join(avail)}" if avail else "\n  还没有任何 profile，跑 python setup_profile.py 新建"))
    data = _read_json(pf, {})
    resume = _read_json(os.path.join(base, "resume.json"), {})
    return Profile(slug, data, resume, base)


def load_or_die(cli_slug=None):
    """脚本入口用：拿不到 profile 就打印人话并退出，不要甩 traceback"""
    try:
        return load(cli_slug)
    except ProfileError as e:
        print(f"\n⚠️  {e}\n", file=sys.stderr)
        raise SystemExit(2)


def new_profile(slug, template="resume_ops"):
    """从模板复制出一个新 profile 目录"""
    tpl = os.path.join(PROFILES_DIR, f"_{template}")
    dst = os.path.join(PROFILES_DIR, slug)
    if os.path.exists(dst):
        raise ProfileError(f"profiles/{slug} 已存在")
    if not os.path.isdir(tpl):
        raise ProfileError(f"模板 profiles/_{template} 不存在")
    shutil.copytree(tpl, dst)
    return dst


def save(profile, key, obj):
    """把某一段写回磁盘（setup.py 用）"""
    path = os.path.join(profile.dir, f"{key}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    return path


# ---------------- 老数据搬家 ----------------
def migrate(slug, move=False, dry=False):
    """把 data/ 根下的个人数据文件搬到 data/<slug>/（老版本单用户布局 → 多人员布局）

    只搬 PERSONAL_FILES 白名单，共享 JD 池（jobs.jsonl / scored.jsonl）留在原地。
    默认复制不删原件，确认没问题后自己删。
    """
    dst = os.path.join(ROOT, "data", slug)
    os.makedirs(dst, exist_ok=True)
    done, skip = [], []
    for name in PERSONAL_FILES:
        old = os.path.join(ROOT, "data", name)
        new = os.path.join(dst, name)
        if not os.path.exists(old):
            continue
        if os.path.exists(new):
            skip.append((name, "目标已存在"))
            continue
        if dry:
            done.append((name, os.path.getsize(old)))
            continue
        try:
            if move:
                shutil.move(old, new)
            else:
                shutil.copy2(old, new)
            done.append((name, os.path.getsize(new)))
        except Exception as e:
            skip.append((name, str(e)[:40]))
    return done, skip


# ---------------- 命令行：python profile_loader.py [list|show|migrate] ----------------
def _cli():
    import sys
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "list"

    if cmd == "list":
        found = list_profiles()
        if not found:
            print("还没有任何人员 profile。新建：./run.sh new")
            return 0
        print(f"共 {len(found)} 个人员（profiles/ 目录）：\n")
        for slug in found:
            try:
                p = load(slug)
                kw = "、".join(p.keywords)
                print(f"  {slug:14} {p.name:8} {p.city:6} {kw}")
                print(f"  {'':14} 账号目录 {p.chrome_profile_dir}  CDP :{p.cdp_port}")
                n = os.path.join(ROOT, "data", slug, "applied.json")
                if os.path.exists(n):
                    try:
                        cnt = len([a for a in json.load(open(n, encoding="utf-8")) if a.get("ok")])
                        print(f"  {'':14} 已投递 {cnt} 个")
                    except Exception:
                        pass
            except Exception as e:
                print(f"  {slug:14} ⚠️  {e}")
        print("\n切换方式：--profile <slug>  或  export BOSS_PROFILE=<slug>")
        # 只在「有人还没有自己的数据、而根下还躺着老数据」时提示，避免每次都刷一行噪音
        root_applied = os.path.join(ROOT, "data", "applied.json")
        if os.path.exists(root_applied):
            need = [s for s in found
                    if not os.path.exists(os.path.join(ROOT, "data", s, "applied.json"))]
            if need:
                print(f"提示：{', '.join(need)} 还没有自己的投递记录，"
                      f"而 data/ 根下还有老版本数据。要搬过去：")
                print(f"      python profile_loader.py migrate <slug>")
        return 0

    if cmd == "show":
        slug = argv[1] if len(argv) > 1 else None
        p = load(slug)
        print(json.dumps({"slug": p.slug, "profile": p.data}, ensure_ascii=False, indent=1))
        return 0

    if cmd == "migrate":
        slug = argv[1] if len(argv) > 1 else None
        p = load(slug)
        move = "--move" in argv
        dry = "--dry" in argv
        done, skip = migrate(p.slug, move=move, dry=dry)
        print(f"迁移到 data/{p.slug}/（{'移动' if move else '复制'}，{'演练' if dry else '执行'}）")
        for name, size in done:
            print(f"  ✅ {name}  {size} bytes")
        for name, why in skip:
            print(f"  ↷ {name}  跳过：{why}")
        if not done and not skip:
            print("  没有可迁移的文件")
        return 0

    print("用法: python profile_loader.py [list | show <slug> | migrate <slug> [--move] [--dry]]")
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
