"""用真实的拖拽事件上传附件简历（走 Boss 自己的 Vue 流程，避免签名问题）

Boss 上传弹窗写的是"拖拽文件到这里"。用 CDP 的 Input.dispatchDragEvent 带上
真实文件路径投进去，浏览器会把 File 对象交给页面的 drop 处理器，
后续的 checkFileType / save.json 都由页面自己发（带正确签名头）。
"""
from __future__ import annotations

import json
import os
import sys
import time

import boss_cdp as B

RESUME_URL = "https://www.zhipin.com/web/geek/resume"

ZONE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const dlg = [...document.querySelectorAll('.dialog-wrap, .dialog-container')]
    .find(e => e.offsetParent !== null && /拖拽文件/.test(clean(e.innerText)));
  if (!dlg) return null;
  const zone = dlg.querySelector('.upload-resume__old, .dialog-body') || dlg;
  const r = zone.getBoundingClientRect();
  return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
          w: r.width, h: r.height};
})()"""

STATE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const dlg = [...document.querySelectorAll('.dialog-wrap, .dialog-container')]
    .find(e => e.offsetParent !== null);
  return {
    dialog: dlg ? clean(dlg.innerText).slice(0, 180) : null,
    btns: dlg ? [...dlg.querySelectorAll('button, .btn, a')].filter(b => b.offsetParent !== null)
                  .map(b => clean(b.innerText)).filter(Boolean).slice(0, 8) : [],
    files: [...document.querySelectorAll('.resume-attachment .annex-item')]
             .map(e => clean(e.innerText).slice(0, 55)),
  };
})()"""


def drag_upload(pdf_path, match=None):
    """match: 用来在附件列表里认出"传上去了"的片段，默认取文件名前 8 个字符"""
    if not os.path.exists(pdf_path):
        return {"ok": False, "err": "file not found"}
    match = match or os.path.splitext(os.path.basename(pdf_path))[0][:8]
    pg, _ = B.open_and_attach(RESUME_URL, network=True, settle=7)
    try:
        pg.clear_network()
        # 打开上传弹窗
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

        zone = pg.evaluate(ZONE_JS)
        if not zone:
            return {"ok": False, "err": "no drop zone"}
        print("拖拽落点:", zone)

        data = {
            "items": [{"mimeType": "application/pdf", "data": "", "title": "",
                       "baseURL": ""}],
            "files": [pdf_path],
            "dragOperationsMask": 1,
        }
        x, y = zone["x"], zone["y"]
        for t in ("dragEnter", "dragOver", "drop"):
            pg.send("Input.dispatchDragEvent", {"type": t, "x": x, "y": y, "data": data})
            time.sleep(0.6)

        # 观察页面是否进入"已选择文件 / 预览"状态
        for i in range(12):
            time.sleep(1.5)
            st = pg.evaluate(STATE_JS)
            print(f"[{i}]", json.dumps(st, ensure_ascii=False)[:230])
            if any(match in f for f in st.get("files") or []):
                return {"ok": True, "state": st}
            # 如果出现确认按钮就点
            done = pg.evaluate(r"""(() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const dlg = [...document.querySelectorAll('.dialog-wrap, .dialog-container')].find(e=>e.offsetParent!==null);
              if (!dlg) return null;
              const b = [...dlg.querySelectorAll('button, .btn, a')].filter(e=>e.offsetParent!==null)
                .find(e => /^(确定添加|确定|确认添加|确认|保存|完成|上传)$/.test(clean(e.innerText)));
              if (b) { b.click(); return clean(b.innerText); }
              return null;
            })()""")
            if done:
                print("  点了:", done)

        ups = [r for r in pg.responses if "upload" in (r.get("url") or "") or "attachment" in (r.get("url") or "")]
        print("相关请求:", [(r.get("status"), (r.get("url") or "")[:80]) for r in ups][:8])
        return {"ok": False, "err": "not in list", "state": pg.evaluate(STATE_JS)}
    finally:
        pg.close()
        B.close_all_pages()


if __name__ == "__main__":
    print(json.dumps(drag_upload(sys.argv[1]), ensure_ascii=False, indent=1)[:1200])
