"""上传 PDF 到 Boss 附件简历（完整三步）

Boss 的上传是三步：
  1) POST /wapi/zpupload/resume/uploadFile.json      -> 返回 previewUrl
  2) 前端渲染预览（我们这环境下渲染不出来，会卡在弹窗上）
  3) POST /wapi/zpgeek/resume/attachment/save.json?previewUrl=...&annexType=0&from=8
第 3 步才是"真正加进附件列表"。这里跳过第 2 步，直接补第 3 步。
"""
from __future__ import annotations

import json
import os
import sys
import time

import boss_cdp as B

RESUME_URL = "https://www.zhipin.com/web/geek/resume"

SAVE_JS = r"""(async (previewUrl) => {
  const url = "/wapi/zpgeek/resume/attachment/save.json?previewUrl=" + encodeURIComponent(previewUrl) + "&annexType=0&from=8";
  const r = await fetch(url, {method: "POST", credentials: "include",
                              headers: {"Content-Type": "application/x-www-form-urlencoded"}});
  const t = await r.text();
  return {status: r.status, body: t.slice(0, 300)};
})"""

LIST_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  return [...document.querySelectorAll('.resume-attachment .annex-item')]
    .map(e => clean(e.innerText).slice(0, 60));
})()"""


def upload(pdf_path):
    if not os.path.exists(pdf_path):
        return {"ok": False, "err": "file not found"}
    pg, _ = B.open_and_attach(RESUME_URL, network=True, settle=7)
    try:
        pg.clear_network()
        # 1. 打开 + 菜单 → 上传简历
        pg.evaluate("(() => {const a=document.querySelector('.resume-attachment .sider-title-operate');if(a)a.click();})()")
        time.sleep(1.0)
        r = pg.evaluate(r"""(() => {
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const it = [...document.querySelectorAll('.resume-attachment .operate-list-item')]
            .find(e => clean(e.innerText) === '上传简历');
          if (!it) return 'no item';
          if ((it.className || '').includes('is-disabled')) return 'disabled';
          it.click(); return 'ok';
        })()""")
        if r != "ok":
            return {"ok": False, "err": f"menu: {r}"}
        time.sleep(2)

        # 2. 投喂文件
        pg.send("DOM.enable")
        doc = pg.send("DOM.getDocument", {"depth": -1, "pierce": True})
        q = pg.send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"],
                                          "selector": 'input[ka="user-resume-upload-file"]'})
        if not q.get("nodeId"):
            return {"ok": False, "err": "no file input"}
        pg.send("DOM.setFileInputFiles", {"nodeId": q["nodeId"], "files": [pdf_path]})

        # 3. 抓 previewUrl
        rid = pg.wait_response("uploadFile.json", timeout=30)
        if not rid:
            return {"ok": False, "err": "uploadFile.json not seen"}
        body = pg.get_body(rid)
        try:
            data = json.loads(body)
        except Exception:
            return {"ok": False, "err": "bad upload response", "raw": body[:200]}
        if data.get("code") != 0:
            return {"ok": False, "err": f"upload code={data.get('code')} {data.get('message')}"}
        preview = (data.get("zpData") or {}).get("previewUrl")
        if not preview:
            return {"ok": False, "err": "no previewUrl", "raw": body[:200]}

        # 4. 补第三步 save
        time.sleep(1.5)
        sr = pg.send("Runtime.evaluate", {
            "expression": f"({SAVE_JS})({json.dumps(preview)})",
            "awaitPromise": True, "returnByValue": True, "userGesture": True,
        }).get("result", {}).get("value")
        time.sleep(2)

        files = pg.evaluate(LIST_JS) or []
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        ok = any(base[:10] in f for f in files)
        return {"ok": ok, "save": sr, "files": files,
                "err": None if ok else "saved but not in list"}
    finally:
        pg.close()
        B.close_all_pages()


if __name__ == "__main__":
    print(json.dumps(upload(sys.argv[1]), ensure_ascii=False, indent=1))
