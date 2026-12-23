"""Boss 附件简历管理：列出 / 备份下载 / 删除 / 上传

用法：
  python attach_resume.py list
  python attach_resume.py backup
  python attach_resume.py delete "<附件简历文件名>"
  python attach_resume.py upload "/path/to/xxx.pdf"
"""
from __future__ import annotations

import json
import os
import sys
import time

import boss_cdp as B

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESUME_URL = "https://www.zhipin.com/web/geek/resume"


def _cli_profile(argv):
    if "--profile" in argv:
        i = argv.index("--profile")
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def bak_dir():
    """附件简历备份目录：跟着人走（data/<slug>/attachments_backup）"""
    import profile_loader as PL
    d = PL.load_or_die(_cli_profile(sys.argv[1:])).pdata("attachments_backup")
    os.makedirs(d, exist_ok=True)
    return d

LIST_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const panel = document.querySelector('.resume-attachment');
  if (!panel) return [];
  return [...panel.querySelectorAll('.annex-item')].map((e, i) => {
    const nameEl = e.querySelector('.annex-name, .name, .file-name, p, span');
    const dl = e.querySelector('a.load-btn, a[type=download]');
    const txt = clean(e.innerText);
    return {
      i,
      text: txt.slice(0, 120),
      name: nameEl ? clean(nameEl.innerText) : txt.split(' ')[0],
      download: dl ? dl.href : null,
    };
  });
})()"""


def _open():
    return B.open_and_attach(RESUME_URL, network=False, settle=7)


def list_files(pg=None):
    own = pg is None
    if own:
        pg, _ = _open()
    try:
        return pg.evaluate(LIST_JS) or []
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def _hover_menu(pg, idx):
    """把鼠标移到第 idx 个附件上，展开操作菜单"""
    box = pg.evaluate(f"""(() => {{
      const e = document.querySelectorAll('.resume-attachment .annex-item')[{idx}];
      if (!e) return null;
      const r = e.getBoundingClientRect();
      return {{x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width}};
    }})()""")
    if not box:
        return False
    pg.send("Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": box["x"], "y": box["y"], "button": "none",
    })
    time.sleep(0.8)
    return True


def backup_downloads(pg=None):
    """把现有附件全部下载到 data/attachments_backup/（逐个点"下载"）"""
    own = pg is None
    if own:
        pg, _ = _open()
    os.makedirs(bak_dir(), exist_ok=True)
    try:
        pg.send("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": bak_dir()})
        files = list_files(pg)
        got = []
        for f in files:
            idx = f["i"]
            _hover_menu(pg, idx)
            ok = pg.evaluate(f"""(() => {{
              const e = document.querySelectorAll('.resume-attachment .annex-item')[{idx}];
              const a = e ? e.querySelector('a.load-btn, a[type=download]') : null;
              if (!a) return false;
              a.removeAttribute('target');
              a.click();
              return true;
            }})()""")
            if ok:
                got.append({"name": f.get("name") or f.get("text", "")[:20]})
            time.sleep(2.5)
        time.sleep(3)
        # 清掉 .crdownload 临时文件
        landed = []
        for fn in os.listdir(bak_dir()):
            if fn.endswith(".crdownload"):
                continue
            landed.append(fn)
        return {"triggered": got, "files": landed}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def delete_file(name_part, pg=None, dry=False):
    """删除名字含 name_part 的附件（先确认菜单里有"删除"）"""
    own = pg is None
    if own:
        pg, _ = _open()
    try:
        files = list_files(pg)
        hit = next((f for f in files if name_part in (f.get("text") or "")), None)
        if not hit:
            return {"ok": False, "err": f"no attachment matching {name_part!r}",
                    "have": [f.get("text", "")[:30] for f in files]}
        idx = hit["i"]
        if dry:
            return {"ok": True, "dry": True, "would_delete": hit.get("text")}
        _hover_menu(pg, idx)
        clicked = pg.evaluate(f"""(() => {{
          const e = document.querySelectorAll('.resume-attachment .annex-item')[{idx}];
          if (!e) return null;
          const del = e.querySelector('.annex-operate-delete');
          if (!del) return 'no delete btn';
          del.click();
          return 'clicked';
        }})()""")
        if clicked != "clicked":
            return {"ok": False, "err": clicked}
        time.sleep(1.5)
        # 二次确认弹窗
        confirmed = pg.evaluate(r"""(() => {
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const btns = [...document.querySelectorAll('.dialog-wrap button, .dialog-container button, .dialog-wrap .btn')]
            .filter(e => e.offsetParent !== null);
          for (const b of btns) {
            const t = clean(b.innerText);
            if (/^(确定|确认|删除)$/.test(t)) { b.click(); return t; }
          }
          return null;
        })()""")
        time.sleep(2.5)
        return {"ok": True, "deleted": hit.get("text"), "confirmed": confirmed}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


def upload_file(pdf_path, pg=None):
    """把本地 PDF 上传为附件简历"""
    own = pg is None
    if own:
        pg, _ = _open()
    try:
        if not os.path.exists(pdf_path):
            return {"ok": False, "err": "file not found"}
        pg.send("DOM.enable")
        doc = pg.send("DOM.getDocument", {"depth": -1, "pierce": True})

        node_id = None
        for sel in ["input[type=file][accept*='pdf']", ".upload-input", "input[type=file]"]:
            try:
                r = pg.send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": sel})
                if r.get("nodeId"):
                    node_id = r["nodeId"]
                    break
            except Exception:
                continue
        if not node_id:
            return {"ok": False, "err": "no file input"}

        pg.send("DOM.setFileInputFiles", {"nodeId": node_id, "files": [pdf_path]})
        time.sleep(3)

        # 可能弹确认框
        for _ in range(3):
            r = pg.evaluate(r"""(() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const btns = [...document.querySelectorAll('.dialog-wrap button, .dialog-container button, .dialog-wrap .btn')]
                .filter(e => e.offsetParent !== null);
              for (const b of btns) {
                const t = clean(b.innerText);
                if (/^(确定|确认|上传|保存|完成)$/.test(t)) { b.click(); return t; }
              }
              return null;
            })()""")
            if not r:
                break
            time.sleep(2)

        time.sleep(2)
        files = list_files(pg)
        base = os.path.basename(pdf_path)
        found = any(base[:12] in (f.get("text") or "") for f in files)
        return {"ok": bool(found), "found": found,
                "files": [f.get("text", "")[:40] for f in files]}
    finally:
        if own:
            pg.close()
            B.close_all_pages()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        for f in list_files():
            print(f"[{f['i']}] {f.get('text')}")
    elif cmd == "backup":
        print(json.dumps(backup_downloads(), ensure_ascii=False, indent=1))
    elif cmd == "delete":
        print(delete_file(sys.argv[2], dry="--dry" in sys.argv))
    elif cmd == "upload":
        print(upload_file(sys.argv[2]))
