# Boss 直聘登录 / 扫码 / 多账号隔离

## 登录流程（初始化后一次即可）

1. 用 `boss_cdp.launch()` 启动带 CDP 的 Chrome（用该人员独立的 `chrome_profile_dir` 和 `cdp_port`）。
   - 登录页：https://www.zhipin.com/web/user/?ka=header-login
2. 用户在浏览器中用 **Boss 直聘 App 扫码**登录。
3. 登录态由 Chrome profile 目录持久化，后续无需重复登录。
4. 若进入「安全验证」页：用户手动点击「点击按钮进行验证」或按钮「验证」。
5. 验证成功标志：
   - `curl -s --noproxy '*' http://127.0.0.1:<port>/json/version` 可访问；
   - 页面右上角出现头像，无登录二维码。

```bash
cd "$BOSS_HUNTER_ROOT" && python -c "import boss_cdp; print(boss_cdp.launch())"
curl -s --noproxy '*' --max-time 5 http://127.0.0.1:<port>/json/version
```

## 登录态自动检测 / Cookie

- 检测是否已登录（是否弹二维码）：`boss_bot.is_logged_in(page)`。
- 登录成功后可保存 cookie/state（`boss_bot.save_state(ctx)`），存到 `data/<slug>/user_cookies.json` 等。
- `data/<slug>/boss_state.json`：登录/浏览器状态。

## 多账号隔离（关键）

- **每个人必须用独立的 Chrome 用户数据目录**（`profile.json.account.chrome_profile_dir`），否则两个账号会互相踢下线。
- **每个人独立 CDP 端口**（`profile.json.account.cdp_port`），各账号错开（9222、9223…）。
- 克隆人员时，`account.chrome_profile_dir` / `cdp_port` 的默认值会按新 slug 重新生成，避免沿用被克隆人的目录。

## CDP 掉线自愈（常用）

- `boss_cdp.open_and_attach(url)` 若检测到 CDP 未就绪（Chrome 掉线/被杀），会自动先 `launch()` 拉起再开页，避免 JD 详情 / 收藏阶段 WinError 10061。
- 掉线根因常为：C 盘近满 / 进程被操作系统回收 / 物理内存不足。
- 现象：日志频繁出现 `CDP 未就绪，自动拉起 Chrome ...`、`WinError 10061`、`Handshake status 500`。
- 建议：先释放 C 盘空间、关掉多余标签页（`boss_cdp.close_all_pages()`），再跑投递，否则投递成功率会被拖累。

## 环境变量

- `BOSS_PY`：指定 Python 解释器（优先使用 bossbot venv）。
- `BOSS_PROFILE`：默认人员 slug，可不带 `--profile`。
- `BOSS_HUNTER_ROOT`：项目根目录（技能里也用它定位项目）。
