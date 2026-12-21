// AoE4 Overlay —— Tauri 版主进程
// 对应 Electron 的 main.js：overlay 窗口 / 设置窗口 / 托盘 / 热键 / 单实例 / 更新检查。

use serde::{Deserialize, Serialize};
use std::sync::Mutex;
use tauri::{
    menu::{MenuBuilder, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, Monitor, PhysicalPosition, PhysicalSize, Wry, WebviewUrl,
    WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_global_shortcut::GlobalShortcutExt;
use tauri_plugin_opener::OpenerExt;

const UPDATE_API: &str =
    "https://gitee.com/api/v5/repos/Passion4ever/aoe4-overlay/releases/latest";
const RELEASES_PAGE: &str = "https://gitee.com/Passion4ever/aoe4-overlay/releases";
#[cfg(windows)]
const WEBVIEW2_PAGE: &str = "https://developer.microsoft.com/microsoft-edge/webview2/";

// ── 配置 ──
#[derive(Serialize, Deserialize, Clone)]
struct Config {
    #[serde(default)]
    profile_id: String,
    #[serde(default = "def_pos")]
    position: String,
    #[serde(default = "def_op")]
    opacity: u32,
    #[serde(default = "def_zoom")]
    zoom: u32,
    #[serde(default = "def_hotkey")]
    hotkey: String,
    #[serde(default = "def_badge")]
    badge_style: String,
    // 横幅显示在哪块显示器：空 = 主显示器；否则是显示器设备名（如 \\.\DISPLAY2）。
    // 记住的显示器被拔掉/找不到时自动退回主显示器。
    #[serde(default)]
    monitor: String,
}
fn def_pos() -> String {
    "top-center".into()
}
fn def_hotkey() -> String {
    "Ctrl+`".into()
}
fn def_badge() -> String {
    "default".into() // default = 简约 svg；ingame = 游戏原版 png
}
fn def_op() -> u32 {
    60
}
fn def_zoom() -> u32 {
    75
}
impl Default for Config {
    fn default() -> Self {
        Config {
            profile_id: String::new(),
            position: def_pos(),
            opacity: def_op(),
            zoom: def_zoom(),
            hotkey: def_hotkey(),
            badge_style: def_badge(),
            monitor: String::new(),
        }
    }
}

#[derive(Serialize, Clone, Default)]
struct UpdateInfo {
    version: String,
    url: String,
}

#[derive(Serialize, Clone)]
struct AppInfo {
    version: String,
    update: Option<UpdateInfo>,
}

#[derive(Default)]
struct AppState {
    update: Mutex<Option<UpdateInfo>>,
    update_item: Mutex<Option<MenuItem<Wry>>>,
    monitor: Mutex<String>,  // 当前配置的目标显示器名（空 = 主显示器），fit_overlay 定位用
    last_fit: Mutex<serde_json::Value>, // 前端最近一次贴合请求的参数与结果，仅供「诊断信息」输出
    fit_count: Mutex<u64>,
    remote_data: Mutex<serde_json::Value>, // 横幅页面上报的在线数据状态（缓存、各数据源是否读得到）
    page: Mutex<serde_json::Value>, // 横幅页面的自检结果（脚本报错、最近一次拉对局的结果等）
    page_load: Mutex<Vec<String>>,  // 横幅页面的加载事件（开始 / 完成），页面压根没加载出来时靠它判断
}

// ── 显示器 ──
#[derive(Serialize, Clone)]
struct MonitorInfo {
    name: String,
    width: u32,
    height: u32,
    x: i32,
    y: i32,
    scale: f64,
    primary: bool,
}

// 目标显示器：配置里记的那块；没配、或那块已不存在，就用主显示器。
fn target_monitor(app: &AppHandle) -> Option<Monitor> {
    let want = app.state::<AppState>().monitor.lock().unwrap().clone();
    if !want.is_empty() {
        if let Ok(list) = app.available_monitors() {
            if let Some(m) = list.into_iter().find(|m| m.name() == Some(&want)) {
                return Some(m);
            }
        }
    }
    app.primary_monitor().ok().flatten()
}

fn set_target_monitor(app: &AppHandle, name: &str) {
    *app.state::<AppState>().monitor.lock().unwrap() = name.to_string();
}

fn config_path(app: &AppHandle) -> std::path::PathBuf {
    let dir = app.path().app_config_dir().unwrap();
    std::fs::create_dir_all(&dir).ok();
    dir.join("config.json")
}

fn load_config(app: &AppHandle) -> Config {
    std::fs::read_to_string(config_path(app))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_config(app: &AppHandle, cfg: &Config) {
    if let Ok(s) = serde_json::to_string_pretty(cfg) {
        std::fs::write(config_path(app), s).ok();
    }
}

// ── overlay 窗口（加载本地复刻横幅）──
fn create_overlay(app: &AppHandle, cfg: &Config) {
    if let Some(w) = app.get_webview_window("overlay") {
        w.close().ok();
    }
    if cfg.profile_id.is_empty() {
        return;
    }
    let align = match cfg.position.as_str() {
        "top-left" => "left",
        "top-right" => "right",
        _ => "center",
    };
    // 配置注入给前端（窗口创建即生效；改设置时窗口会重建）
    let init = format!(
        "window.__PROFILE__={:?};window.__OPACITY__={};window.__ZOOM__={};window.__ALIGN__={:?};window.__BADGE__={:?};",
        cfg.profile_id,
        cfg.opacity as f64 / 100.0,
        cfg.zoom as f64 / 100.0,
        align,
        cfg.badge_style
    );

    if let Ok(win) = WebviewWindowBuilder::new(app, "overlay", WebviewUrl::App("index.html".into()))
        .title("AoE4 Overlay")
        .inner_size(600.0, 140.0) // 初始占位；前端量好内容后 fit_overlay 贴合
        .position(0.0, 0.0)
        .transparent(true)
        .decorations(false)
        // 无边框窗口默认带系统阴影，Windows 会贴着窗口画一圈 1px 的边线（Win10 上是一条清楚的灰线）。
        // 横幅是透明底圆角的，外面套一个矩形线框很难看，关掉。关掉后窗口内外框相等，贴边补偿自动为 0。
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .focused(false)
        .initialization_script(&init)
        .on_page_load(|w, payload| {
            let st = w.app_handle().state::<AppState>();
            let mut log = st.page_load.lock().unwrap();
            if log.len() >= 20 {
                log.remove(0);
            }
            log.push(format!("{:?} {}", payload.event(), payload.url()));
        })
        .build()
    {
        win.set_ignore_cursor_events(true).ok();
        #[cfg(windows)]
        taskbar_guard::install(&win, true);
    }
}

// ── 设置窗口 ──
fn open_settings(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("settings") {
        w.unminimize().ok(); // 最小化的窗口要先恢复，否则 show/focus 唤不起（托盘点击 bug）
        w.show().ok();
        w.set_focus().ok();
        return;
    }
    WebviewWindowBuilder::new(app, "settings", WebviewUrl::App("setup.html".into()))
        .title("AoE4 Overlay 设置")
        .inner_size(500.0, 680.0) // 初始接近最终；前端 fit_settings 再精确贴合
        .resizable(false)
        .maximizable(false) // 固定表单，不需要最大化
        .center()
        .visible(false) // 先隐藏，内容就绪后由 fit_settings 显示，避免白屏闪烁
        .build()
        .ok();
    #[cfg(windows)]
    if let Some(w) = app.get_webview_window("settings") {
        taskbar_guard::install(&w, false);
    }
}

// 显示 / 隐藏横幅（托盘菜单与全局热键共用）。
// 重新显示时让前端再贴合一次：隐藏期间换了对局、分辨率或显示器布局的话，尺寸和位置可能已过期。
fn toggle_overlay(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("overlay") {
        if w.is_visible().unwrap_or(false) {
            w.hide().ok();
        } else {
            w.show().ok();
            app.emit("refit", ()).ok();
        }
    }
}

// ── 托盘 ──
fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let update_item = MenuItem::with_id(app, "update", "（已是最新）", false, None::<&str>)?;
    let toggle = MenuItem::with_id(app, "toggle", "显示 / 隐藏", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "设置", true, None::<&str>)?;
    let diag = MenuItem::with_id(app, "diag", "诊断信息", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
    let menu = MenuBuilder::new(app)
        .item(&update_item)
        .item(&toggle)
        .item(&settings)
        .item(&diag)
        .item(&quit)
        .build()?;

    app.state::<AppState>()
        .update_item
        .lock()
        .unwrap()
        .replace(update_item);

    TrayIconBuilder::with_id("tray")
        .icon(app.default_window_icon().unwrap().clone())
        .tooltip("AoE4 Overlay by Gold~")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "toggle" => toggle_overlay(app),
            "settings" => open_settings(app),
            "diag" => open_diagnostics(app),
            "quit" => app.exit(0),
            "update" => {
                if let Some(u) = app.state::<AppState>().update.lock().unwrap().clone() {
                    app.opener().open_url(u.url, None::<&str>).ok();
                }
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            // 单击托盘打开设置
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                open_settings(tray.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

// ── 全局热键 ──
fn register_hotkey(app: &AppHandle, hotkey: &str) {
    let gs = app.global_shortcut();
    gs.unregister_all().ok();
    if hotkey.is_empty() {
        return;
    }
    // 反引号键转成 Tauri 能识别的 Backquote
    let mapped = hotkey.replace('`', "Backquote");
    gs.on_shortcut(mapped.as_str(), |app, _sc, event| {
        if event.state() == tauri_plugin_global_shortcut::ShortcutState::Pressed {
            toggle_overlay(app);
        }
    })
    .ok();
}

// ── 更新检查（Gitee）──
fn ver_parts(s: &str) -> Vec<u32> {
    s.trim_start_matches(['v', 'V'])
        .split('.')
        .map(|x| x.parse().unwrap_or(0))
        .collect()
}
fn is_newer(remote: &str, local: &str) -> bool {
    let (a, b) = (ver_parts(remote), ver_parts(local));
    for i in 0..a.len().max(b.len()) {
        let (x, y) = (*a.get(i).unwrap_or(&0), *b.get(i).unwrap_or(&0));
        if x != y {
            return x > y;
        }
    }
    false
}

fn check_update(app: AppHandle) {
    std::thread::spawn(move || {
        let body = match ureq::get(UPDATE_API)
            .set("User-Agent", "AoE4Overlay")
            .call()
            .and_then(|r| r.into_string().map_err(Into::into))
        {
            Ok(b) => b,
            Err(_) => return, // 连不上：静默
        };
        let json: serde_json::Value = match serde_json::from_str(&body) {
            Ok(j) => j,
            Err(_) => return,
        };
        let tag = json["tag_name"].as_str().unwrap_or("");
        let local = app.package_info().version.to_string();
        if tag.is_empty() || !is_newer(tag, &local) {
            return;
        }
        // 下载链接：body 里的链接 → exe 附件直链 → release 页
        let url = json["body"]
            .as_str()
            .and_then(|b| {
                b.split_whitespace()
                    .find(|w| w.starts_with("http://") || w.starts_with("https://"))
                    .map(|s| s.trim_end_matches(')').to_string())
            })
            .or_else(|| {
                json["assets"].as_array().and_then(|arr| {
                    arr.iter()
                        .filter_map(|a| a["browser_download_url"].as_str())
                        .find(|u| u.to_lowercase().ends_with(".exe"))
                        .map(|s| s.to_string())
                })
            })
            .unwrap_or_else(|| RELEASES_PAGE.to_string());

        let info = UpdateInfo {
            version: tag.trim_start_matches(['v', 'V']).to_string(),
            url,
        };
        let state = app.state::<AppState>();
        *state.update.lock().unwrap() = Some(info.clone());
        // 托盘条目
        if let Some(item) = state.update_item.lock().unwrap().as_ref() {
            item.set_text(format!("↑ 新版 v{} — 点击下载", info.version)).ok();
            item.set_enabled(true).ok();
        }
        // 通知已打开的设置窗口
        app.emit("update-available", info).ok();
    });
}

// ── IPC 命令 ──
#[tauri::command]
fn get_config(app: AppHandle) -> Config {
    load_config(&app)
}

#[tauri::command]
fn get_app_info(app: AppHandle) -> AppInfo {
    AppInfo {
        version: app.package_info().version.to_string(),
        update: app.state::<AppState>().update.lock().unwrap().clone(),
    }
}

#[tauri::command]
fn launch_overlay(app: AppHandle, config: Config) {
    save_config(&app, &config);
    set_target_monitor(&app, &config.monitor);
    register_hotkey(&app, &config.hotkey);
    let align = match config.position.as_str() {
        "top-left" => "left",
        "top-right" => "right",
        _ => "center",
    };
    if let Some(w) = app.get_webview_window("overlay") {
        // 横幅已存在：推送新配置让前端实时更新，窗口不销毁、横幅不消失
        w.show().ok();
        app.emit(
            "config-changed",
            serde_json::json!({
                "profileId": config.profile_id,
                "opacity": config.opacity as f64 / 100.0,
                "zoom": config.zoom as f64 / 100.0,
                "align": align,
                "badge": config.badge_style,
            }),
        )
        .ok();
    } else {
        // 首次（之前没 profile）：创建横幅窗口
        create_overlay(&app, &config);
    }
    if let Some(w) = app.get_webview_window("settings") {
        w.close().ok();
    }
}

#[tauri::command]
fn open_external(app: AppHandle, url: String) {
    app.opener().open_url(url, None::<&str>).ok();
}

// 设置窗口列出可选显示器（只有一块时前端不显示这一项）。
#[tauri::command]
fn list_monitors(app: AppHandle) -> Vec<MonitorInfo> {
    let primary = app
        .primary_monitor()
        .ok()
        .flatten()
        .and_then(|m| m.name().cloned());
    let mut list: Vec<MonitorInfo> = app
        .available_monitors()
        .unwrap_or_default()
        .iter()
        .filter_map(|m| {
            let name = m.name()?.clone();
            Some(MonitorInfo {
                primary: Some(&name) == primary.as_ref(),
                name,
                width: m.size().width,
                height: m.size().height,
                x: m.position().x,
                y: m.position().y,
                scale: m.scale_factor(),
            })
        })
        .collect();
    list.sort_by_key(|m| (m.x, m.y)); // 按桌面上从左到右排
    list
}

// 设置窗口自适应到内容真实尺寸，保证任意缩放比下 CSS 视口正好 = 设计尺寸(宽 400)，
// 底部按钮/页脚不被裁。居中显示。
// 算法同 fit_overlay：「当前客户区物理尺寸 × 内容CSS ÷ 视口CSS」，不依赖任何缩放因子。
#[tauri::command]
fn fit_settings(app: AppHandle, width: f64, height: f64, vw: f64, vh: f64) {
    if vw < 1.0 || vh < 1.0 || width < 1.0 || height < 1.0 {
        return;
    }
    if let Some(w) = app.get_webview_window("settings") {
        let Ok(cur) = w.inner_size() else { return };
        if cur.width == 0 || cur.height == 0 {
            return; // 最小化时客户区为 0，没法按比例推算
        }
        let mut new_w = (cur.width as f64 * width / vw).ceil();
        let mut new_h = (cur.height as f64 * height / vh).ceil();
        // 小屏 / 高缩放（如 1366×768@125%、1080p@175%）下内容可能比屏幕还高：
        // 限制在所在显示器的工作区内（扣掉标题栏和边框），超出的部分由页面滚动。
        if let Ok(Some(m)) = w.current_monitor() {
            let area = m.work_area().size;
            let (deco_w, deco_h) = w
                .outer_size()
                .map(|o| {
                    (
                        o.width.saturating_sub(cur.width),
                        o.height.saturating_sub(cur.height),
                    )
                })
                .unwrap_or((0, 0));
            new_w = new_w.min(area.width.saturating_sub(deco_w) as f64);
            new_h = new_h.min(area.height.saturating_sub(deco_h) as f64);
        }
        let (new_w, new_h) = (new_w.max(200.0) as u32, new_h.max(200.0) as u32);
        if new_w != cur.width || new_h != cur.height {
            w.set_size(PhysicalSize::new(new_w, new_h)).ok();
            w.center().ok();
        }
        // 内容已就绪+贴合，此刻才显示（窗口创建时是隐藏的）→ 不白屏闪烁
        if !w.is_visible().unwrap_or(true) {
            w.show().ok();
            w.set_focus().ok();
        }
    }
}

// 前端量好横幅 CSS 尺寸(width/height) + 当前视口 CSS 尺寸(vw/vh)后调用。
//
// 尺寸：WebView2 的 devicePixelRatio 不一定等于 Tauri 的窗口缩放因子，所以不拿 CSS 尺寸直接当窗口尺寸，
// 而是用「当前客户区物理宽 × 横幅CSS ÷ 视口CSS」推出新的物理宽 —— 这个式子里两种缩放因子都约掉了，
// 任意缩放比、窗口刚跨到另一块缩放不同的屏上都成立，视口等于横幅时结果就是当前值（不动点）。
//
// 位置：全部用物理像素，按目标显示器在虚拟桌面上的坐标算（副屏的 x/y 可以是负数），左/中/右贴顶。
//
// 返回值：这次是否动了窗口。动了的话视口要过一会儿才跟上，前端会稍后再调一次核对，直到返回 false。
#[tauri::command]
fn fit_overlay(
    app: AppHandle,
    width: f64,
    height: f64,
    align: String,
    vw: f64,
    vh: f64,
    dpr: f64,
) -> bool {
    let changed = fit_overlay_window(&app, width, height, &align, vw, vh);
    let st = app.state::<AppState>();
    let count = {
        let mut c = st.fit_count.lock().unwrap();
        *c += 1;
        *c
    };
    *st.last_fit.lock().unwrap() = serde_json::json!({
        "count": count, "changed": changed, "align": align,
        "bar": { "width": width, "height": height },
        "viewport": { "width": vw, "height": vh },
        "dpr": dpr,
    });
    changed
}

fn fit_overlay_window(app: &AppHandle, width: f64, height: f64, align: &str, vw: f64, vh: f64) -> bool {
    if vw < 1.0 || vh < 1.0 || width < 1.0 || height < 1.0 {
        return false;
    }
    let Some(w) = app.get_webview_window("overlay") else {
        return false;
    };
    let Ok(cur) = w.inner_size() else {
        return false;
    };
    if cur.width == 0 || cur.height == 0 {
        return false;
    }
    let mut changed = false;

    let new_w = (cur.width as f64 * width / vw).ceil().clamp(50.0, 16000.0) as u32;
    let new_h = (cur.height as f64 * height / vh).ceil().clamp(20.0, 8000.0) as u32;
    if new_w != cur.width || new_h != cur.height {
        w.set_size(PhysicalSize::new(new_w, new_h)).ok();
        changed = true;
    }

    // 无边框窗口默认带系统阴影边框：外框比可见的客户区左右各宽出一圈看不见的边
    // （厚度随缩放比变；Win11 顶部还多 1~2px）。反向补偿它，让「可见横幅」真正贴边。
    // 必须在改完尺寸之后重新读内外宽，拿改之前的内宽去减新外宽会把尺寸变化量错算成边框。
    let inner_w = w.inner_size().map(|s| s.width).unwrap_or(new_w) as f64;
    let outer_w = w.outer_size().map(|s| s.width as f64).unwrap_or(inner_w);
    let border = ((outer_w - inner_w) / 2.0).max(0.0); // 单侧不可见边框

    let Some(mon) = target_monitor(app) else {
        return changed;
    };
    let (mon_x, mon_y) = (mon.position().x as f64, mon.position().y);
    let mon_w = mon.size().width as f64;
    let m = 2.0; // 期望可见边距(物理px)，贴边
    let x = match align {
        "left" => mon_x + m - border,
        "right" => mon_x + mon_w - outer_w + border - m,
        _ => mon_x + (mon_w - outer_w) / 2.0,
    };
    let target = PhysicalPosition::new(x.round() as i32, mon_y);
    if w.outer_position().ok() != Some(target) {
        w.set_position(target).ok();
        changed = true;
    }
    changed
}

// 横幅页面上报在线数据的状态（见 index.html 的 reportRemote）。只存下来给诊断信息用。
#[tauri::command]
fn report_remote_data(app: AppHandle, report: serde_json::Value) {
    *app.state::<AppState>().remote_data.lock().unwrap() = report;
}

// 页面直接请求 aoe4world 失败时的备用通道（见 index.html 的 apiGet）：由程序本体代为请求。
// aoe4world 按浏览器标识拒绝请求：标识里的 Chrome/Edge 版本太旧（实测 144 及以下）会被当成
// 伪造标识的爬虫返回 429，WebView2 更新被禁用的机器上横幅因此永远不出现。
// 这里用如实的程序标识（AoE4Overlay/版本号）请求，不冒充浏览器。
// 只允许访问 aoe4world 公开接口下的路径（字母、数字和 / _ -），不是通用的联网入口。
#[tauri::command(async)]
fn api_get(app: AppHandle, path: String) -> Result<serde_json::Value, String> {
    let ok = !path.is_empty()
        && path.len() <= 120
        && path
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '/' | '_' | '-'));
    if !ok {
        return Err("bad path".into());
    }
    let body = ureq::get(&format!("https://aoe4world.com/api/v0/{path}"))
        .set(
            "User-Agent",
            &format!("AoE4Overlay/{}", app.package_info().version),
        )
        .timeout(std::time::Duration::from_secs(15))
        .call()
        .map_err(|e| e.to_string())?
        .into_string()
        .map_err(|e| e.to_string())?;
    serde_json::from_str(&body).map_err(|e| e.to_string())
}

// 横幅页面的自检结果（见 index.html 开头的 __health）。同样只存下来给诊断信息用。
#[tauri::command]
fn report_page(app: AppHandle, report: serde_json::Value) {
    *app.state::<AppState>().page.lock().unwrap() = report;
}

// ── 诊断信息 ──
// 把显示器布局、缩放、窗口实际矩形、WebView2 版本写进配置目录下的 diagnostics.txt 并打开。
// 兼容性问题多半只在别人的机器上出现，有这份文本才知道那台机器上各个数是多少。
fn diagnostics(app: &AppHandle) -> String {
    use std::fmt::Write;
    let mut s = String::new();
    let st = app.state::<AppState>();
    let _ = writeln!(s, "AoE4 Overlay v{}", app.package_info().version);
    let _ = writeln!(
        s,
        "系统: {} {}",
        std::env::consts::OS,
        std::env::consts::ARCH
    );
    let _ = writeln!(
        s,
        "WebView: {}",
        tauri::webview_version().unwrap_or_else(|e| format!("未检测到 ({e})"))
    );
    let cfg = load_config(app);
    let _ = writeln!(
        s,
        "配置: position={} zoom={} opacity={} hotkey={:?} badge={} monitor={:?}",
        cfg.position, cfg.zoom, cfg.opacity, cfg.hotkey, cfg.badge_style, cfg.monitor
    );
    let _ = writeln!(s, "\n[显示器]（坐标与尺寸均为物理像素）");
    let primary = app
        .primary_monitor()
        .ok()
        .flatten()
        .and_then(|m| m.name().cloned());
    for m in app.available_monitors().unwrap_or_default() {
        let wa = m.work_area();
        let _ = writeln!(
            s,
            "{:?}{} 位置=({},{}) 尺寸={}x{} 工作区=({},{}) {}x{} 缩放={}",
            m.name(),
            if m.name() == primary.as_ref() { " [主]" } else { "" },
            m.position().x,
            m.position().y,
            m.size().width,
            m.size().height,
            wa.position.x,
            wa.position.y,
            wa.size.width,
            wa.size.height,
            m.scale_factor()
        );
    }
    let _ = writeln!(
        s,
        "横幅目标显示器: {:?}",
        target_monitor(app).and_then(|m| m.name().cloned())
    );
    for label in ["overlay", "settings"] {
        let _ = writeln!(s, "\n[{label} 窗口]");
        let Some(w) = app.get_webview_window(label) else {
            let _ = writeln!(s, "未创建");
            continue;
        };
        let _ = writeln!(
            s,
            "可见={:?} 缩放因子={:?}\n客户区={:?}\n外框={:?} 外框位置={:?}\n所在显示器={:?}",
            w.is_visible().ok(),
            w.scale_factor().ok(),
            w.inner_size().ok(),
            w.outer_size().ok(),
            w.outer_position().ok(),
            w.current_monitor()
                .ok()
                .flatten()
                .and_then(|m| m.name().cloned())
        );
    }
    let _ = writeln!(
        s,
        "\n[横幅最近一次贴合请求]（bar / viewport 为 CSS 像素）\n{}",
        st.last_fit.lock().unwrap()
    );
    let _ = writeln!(
        s,
        "\n[横幅页面]（load = 页面加载事件；page = 页面自检：fetch 是最近一次拉对局的结果，errors 是脚本报错）\nload = {:?}\npage = {}",
        st.page_load.lock().unwrap(),
        st.page.lock().unwrap()
    );
    let _ = writeln!(
        s,
        "\n[在线数据]（cache = 本机缓存的那份；sources = 逐个数据源实测，仅在探测后才有）\n{}",
        st.remote_data.lock().unwrap()
    );
    s
}

// 同一份信息的结构化版本，给自动化测试读。
fn diagnostics_json(app: &AppHandle) -> serde_json::Value {
    use serde_json::json;
    let mon_json = |m: &Monitor| {
        let wa = m.work_area();
        json!({
            "name": m.name(),
            "x": m.position().x, "y": m.position().y,
            "width": m.size().width, "height": m.size().height,
            "work_area": { "x": wa.position.x, "y": wa.position.y,
                           "width": wa.size.width, "height": wa.size.height },
            "scale": m.scale_factor(),
        })
    };
    let win_json = |label: &str| match app.get_webview_window(label) {
        None => json!(null),
        Some(w) => {
            let inner = w.inner_size().ok();
            let outer = w.outer_size().ok();
            let pos = w.outer_position().ok();
            let ipos = w.inner_position().ok();
            json!({
                "visible": w.is_visible().ok(),
                "scale_factor": w.scale_factor().ok(),
                "inner": inner.map(|s| json!({ "width": s.width, "height": s.height })),
                "outer": outer.map(|s| json!({ "width": s.width, "height": s.height })),
                "outer_position": pos.map(|p| json!({ "x": p.x, "y": p.y })),
                "inner_position": ipos.map(|p| json!({ "x": p.x, "y": p.y })),
                "monitor": w.current_monitor().ok().flatten().and_then(|m| m.name().cloned()),
            })
        }
    };
    json!({
        "version": app.package_info().version.to_string(),
        "webview": tauri::webview_version().ok(),
        "config": load_config(app),
        "monitors": app.available_monitors().unwrap_or_default().iter().map(mon_json).collect::<Vec<_>>(),
        "primary_monitor": app.primary_monitor().ok().flatten().and_then(|m| m.name().cloned()),
        "target_monitor": target_monitor(app).as_ref().map(mon_json),
        "overlay": win_json("overlay"),
        "settings": win_json("settings"),
        "last_fit": app.state::<AppState>().last_fit.lock().unwrap().clone(),
        "remote_data": app.state::<AppState>().remote_data.lock().unwrap().clone(),
        "page": app.state::<AppState>().page.lock().unwrap().clone(),
        "page_load": app.state::<AppState>().page_load.lock().unwrap().clone(),
    })
}

// 无人值守导出：`AoE4Overlay.exe --dump-diagnostics <目录>`。
// 程序是单实例的，这条命令会被转交给正在运行的那个实例，由它把当前状态写成
// <目录>/diagnostics.txt 和 diagnostics.json（先写临时文件再改名，读的一方不会读到半截）。
fn dump_diagnostics(app: &AppHandle, dir: &std::path::Path) {
    std::fs::create_dir_all(dir).ok();
    std::fs::write(dir.join("diagnostics.txt"), diagnostics(app)).ok();
    let tmp = dir.join("diagnostics.json.tmp");
    let json = serde_json::to_string_pretty(&diagnostics_json(app)).unwrap_or_default();
    if std::fs::write(&tmp, json).is_ok() {
        std::fs::rename(&tmp, dir.join("diagnostics.json")).ok();
    }
}

fn open_diagnostics(app: &AppHandle) {
    // 先让横幅页面报一下在线数据的缓存状态（只读本地缓存，不联网），稍等它回报再写文件
    app.emit("probe-remote", false).ok();
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(500));
        let path = config_path(&app).with_file_name("diagnostics.txt");
        if std::fs::write(&path, diagnostics(&app)).is_ok() {
            app.opener()
                .open_path(path.to_string_lossy(), None::<&str>)
                .ok();
        }
    });
}

// ── 绕开 tao 在「任务栏重建」时的死锁（仅 Windows）──
// 系统重建任务栏时（资源管理器重启；Win10 一代内核上，登录后第一次把缩放改到 150% 也会）会向所有顶层窗口
// 广播 "TaskbarCreated"。tao 0.35 处理这条消息时拿着窗口状态锁去调任务栏接口（ITaskbarList::DeleteTab），
// 这个调用内部会派发消息；恰好有主题更新在排队时，系统会重入窗口过程发 WM_WINDOWPOSCHANGING，
// tao 在那里再去拿同一把锁 —— 主线程自己等自己，永久卡死：横幅还在画，但托盘、热键、设置窗口全部没反应。
// 云端 Windows Server 2022 上抓到的主线程调用栈就是这条路径，v1.3.0 同样如此。
// tao 0.36 起已改成先放锁再调用，但 tauri 2.11 锁定的是 tao 0.35，要升 tauri 才能带上。
// 做法：给窗口再挂一层窗口过程，抢在 tao 之前把这条消息截下来，不交给它；
// 需要从任务栏隐藏的窗口（横幅）由这里直接调同一个系统接口 —— 这时没有任何锁被拿着，
// 调用期间系统再怎么重入窗口过程，tao 都能正常拿到它的锁。与 tao 上游的改法等价。
// 这里故意不调用任何 tauri 的接口：窗口过程可能在 tauri 正忙的时候被系统重入。
// tauri 升级到带 tao 0.36+ 的版本后这一段可以删掉。
#[cfg(windows)]
mod taskbar_guard {
    use std::sync::OnceLock;
    use tauri::WebviewWindow;
    use windows::core::w;
    use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_SERVER};
    use windows::Win32::UI::Shell::{
        DefSubclassProc, ITaskbarList, RemoveWindowSubclass, SetWindowSubclass, TaskbarList,
    };
    use windows::Win32::UI::WindowsAndMessaging::{RegisterWindowMessageW, WM_NCDESTROY};

    static TASKBAR_CREATED: OnceLock<u32> = OnceLock::new();
    const SUBCLASS_ID: usize = 0xA0E4;

    // refdata：这个窗口是否要从任务栏隐藏（非 0 = 是）
    unsafe extern "system" fn proc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
        _id: usize,
        skip_taskbar: usize,
    ) -> LRESULT {
        let taskbar_created =
            *TASKBAR_CREATED.get_or_init(|| unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) });
        if msg == taskbar_created && taskbar_created != 0 {
            if skip_taskbar != 0 {
                // 主线程的 COM 在建窗口时已由 tao 初始化过；万一失败就只是这次不隐藏，不影响别的
                let list: windows::core::Result<ITaskbarList> =
                    unsafe { CoCreateInstance(&TaskbarList, None, CLSCTX_SERVER) };
                if let Ok(list) = list {
                    unsafe {
                        let _ = list.HrInit();
                        let _ = list.DeleteTab(hwnd);
                    }
                }
            }
            return LRESULT(0);
        }
        if msg == WM_NCDESTROY {
            let _ = unsafe { RemoveWindowSubclass(hwnd, Some(proc), SUBCLASS_ID) };
        }
        unsafe { DefSubclassProc(hwnd, msg, wparam, lparam) }
    }

    // 必须在创建窗口的线程（主线程）上调用；后挂的窗口过程先被调用，所以能抢在 tao 前面
    pub fn install(win: &WebviewWindow, skip_taskbar: bool) {
        if let Ok(hwnd) = win.hwnd() {
            let _ = unsafe { SetWindowSubclass(hwnd, Some(proc), SUBCLASS_ID, skip_taskbar as usize) };
        }
    }
}

// ── WebView2 运行时检查（仅 Windows）──
// 没装 WebView2 时所有窗口都建不出来，而建窗失败是被静默吞掉的 —— 结果就是只有一个点了没反应的托盘图标。
// 所以启动时先查一下，缺了就用系统原生对话框说明原因（原生对话框不依赖 WebView2）。
#[cfg(windows)]
fn webview2_missing_prompt(app: &AppHandle) {
    use windows::core::HSTRING;
    use windows::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, IDOK, MB_ICONWARNING, MB_OKCANCEL, MB_SETFOREGROUND,
    };
    let text = HSTRING::from(
        "这台电脑缺少 Microsoft Edge WebView2 运行时，AoE4 Overlay 无法显示界面。\n\n\
         点「确定」打开微软官方下载页：选「Evergreen 引导程序」下载并安装，\
         装完后重新打开本程序即可。",
    );
    let title = HSTRING::from("AoE4 Overlay");
    let ok = unsafe {
        MessageBoxW(
            None,
            &text,
            &title,
            MB_OKCANCEL | MB_ICONWARNING | MB_SETFOREGROUND,
        )
    } == IDOK;
    if ok {
        app.opener().open_url(WEBVIEW2_PAGE, None::<&str>).ok();
    }
}

// 程序已在运行时又被启动了一次（单实例插件把那次的命令行转交过来）
fn second_launch(app: &AppHandle, argv: &[String], cwd: &str) {
    // 带了 --dump-diagnostics <目录>：只导出诊断信息，不弹设置窗口
    if let Some(i) = argv.iter().position(|a| a == "--dump-diagnostics") {
        if let Some(dir) = argv.get(i + 1) {
            dump_diagnostics(app, &std::path::Path::new(cwd).join(dir));
        }
        return;
    }
    // --probe-remote-data：让横幅页面把每个在线数据源各读一次，结果随下一次诊断导出给出
    if argv.iter().any(|a| a == "--probe-remote-data") {
        app.emit("probe-remote", true).ok();
        return;
    }
    open_settings(app);
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, argv, cwd| {
            // 这个回调是在窗口过程里被同步调用的（另一个进程 SendMessage 过来）。系统会在本程序等别的
            // 跨进程调用返回的空当把它插进来 —— 比如设置窗口正在销毁、tauri 正拿着它的窗口表的时候。
            // 这时再同步去查窗口或建窗口，tauri 运行时会因为窗口表正被占用而直接崩溃退出。
            // 所以这里什么都不做，只把事情排进事件循环，等手头的事做完再处理。
            // （在主线程上直接调 run_on_main_thread 是当场执行，不排队，所以借一个线程转一下。）
            let app = app.clone();
            std::thread::spawn(move || {
                let app2 = app.clone();
                app.run_on_main_thread(move || second_launch(&app2, &argv, &cwd)).ok();
            });
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(AppState::default())
        .invoke_handler(tauri::generate_handler![
            get_config,
            get_app_info,
            launch_overlay,
            open_external,
            list_monitors,
            report_remote_data,
            report_page,
            api_get,
            fit_overlay,
            fit_settings
        ])
        .on_window_event(|window, event| {
            // 横幅所在屏的缩放比变了（改了系统缩放，或被挪到另一块缩放不同的屏）：
            // 系统会按新缩放重设窗口大小，通知前端重新贴合一次。
            if window.label() == "overlay" {
                if let WindowEvent::ScaleFactorChanged { .. } = event {
                    window.app_handle().emit("refit", ()).ok();
                }
            }
        })
        .setup(|app| {
            let handle = app.handle().clone();
            #[cfg(windows)]
            if tauri::webview_version().is_err() {
                webview2_missing_prompt(&handle);
                std::process::exit(0);
            }
            build_tray(&handle)?;
            let cfg = load_config(&handle);
            set_target_monitor(&handle, &cfg.monitor);
            if cfg.profile_id.is_empty() {
                open_settings(&handle);
            } else {
                create_overlay(&handle, &cfg);
                register_hotkey(&handle, &cfg.hotkey);
            }
            check_update(handle);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|_app, event| {
            // 关闭所有窗口不退出（常驻托盘）；只有托盘“退出”(app.exit) 才真退。
            if let tauri::RunEvent::ExitRequested { code, api, .. } = event {
                if code.is_none() {
                    api.prevent_exit();
                }
            }
        });
}
