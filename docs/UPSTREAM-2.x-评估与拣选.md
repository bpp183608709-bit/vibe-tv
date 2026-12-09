# 上游 Aerial 2.x 与我们的分叉：评估、取舍与可拣选清单

2026-12-09。分叉点是 Aerial **1.69 / versionCode 85**（上游 `a4df8c5`，2026-11-11 导入），
本仓库现在 **10000 / 1.81**。本次对标的基线锁定在 **`d38f1f5` = 2.27 / versionCode 184**
（2026-12-08 11:17），口径与复现方式见 [UPSTREAM-BASELINE.md](UPSTREAM-BASELINE.md)。

- 上游从 1.69 之后走了 **702 个提交 / 291 个文件**；
- 我们这边 **144 个提交 / 368 个文件**；
- **25 个文件两边都改过**（`MainActivity`、`HomeGuardService`、`SystemState`、`HomeScreen`、
  `ControlCenter`、`ConfigReceiver`、五份 `strings.xml` 等），这 25 个就是"不能 merge、只能重放"的部分。

取上游的方式：`git remote add upstream git@github.com:pengchujin/aerial-tv.git && git fetch upstream main`。

---

## 1. 锁定时把 Aerial 拉回首页，是否比我们的锁屏更稳

结论：**不是更科学，是更少组件**。执法点两边同源，上游省掉一个前台 Activity，代价是孩子
看不到"为什么被锁、还剩多少"。我们缺的只有一处：**锁之前的提示**。

### 1.1 两边的执法点

| | 上游 Kids 模式 | 我们的 Parental |
|---|---|---|
| 谁来执法 | `guard/HomeGuardService` 无障碍服务看窗口变化，`KidsWatch.tick` 每 2–10 秒复查 | `HomeGuardService` 同一条窗口变化（`gateIfNeeded` / 1064 行「a limit is used up」分支）+ `ParentalClock` 每秒一次 |
| 锁的载体 | Aerial 的 Home 自己（`KidsMode` 画锁定原因），不是新 Activity | `LockActivity`（`singleInstance`、`excludeFromRecents`、`stateNotNeeded`） |
| 重复拉起的节流 | `bringBack` 3 秒 | `LockActivity.bringUp` 2 秒（`RETRY_MS`）+ `inFront` 不重复 |
| 待机 | `isInteractive` + 间隔超过 2 tick 不计时 + `screenOff` 时 `rearm()` | `PlaybackSignal.screenOn()` + `MAX_TICK_MS` 钳制（`WatchTimer` 138 行） |
| 谁会被挡 | `keepsAway`：锁定后所有应用，输入法/系统弹窗/设置/信号源播放器放行 | `gateIfNeeded` + `needsPin`：只挡商店/管理器、设置（PIN 开着时）、严格模式下的视频应用；`NEVER_TAKEN_BACK` 放行系统面板 |
| 失败可见性 | `DiagLog` + `ConfigReceiver` 诊断串 | `DiagLog.i("could not put the lock in front: …")` + `--ez parental_state` |

两边都是"窗口一变就重新压上去"，而且都在**同一个无障碍服务**里做，所以上游那套在 300 多台
机型上验证过的稳定性，我们这几条用的是同一套底层事实，不是另一条路。

### 1.2 上游确实更好的一处

`KidsWatch.warnIfDue`：锁之前 5 分钟、1 分钟各提示一次（`kids_warn` / `kids_warn_break`）。
这条我们没有——孩子是"看着看着突然一屏"，这一屏本身没有错，但少了一次缓冲。

### 1.3 建议（未实施，需真机）

- **锁前提示**：`ParentalClock` 每秒已经有 `remaining`，只要在跨过 5 分钟 / 1 分钟时弹一条
  悬浮条（`SYSTEM_ALERT_WINDOW` 我们早就声明了，见 `AndroidManifest.xml` 27 行）。
  计时、去重、跨天重置都跟着 `WatchTimer` 的 deadline 走，不另开一个计数器。
- 不做：把锁屏换成"拉回首页"。那会把"今天为什么不能看、还有几分钟、可以去做题"这三件事
  从屏幕上拿掉，等于用稳定性换信息的倒退；而稳定性上我们并没有输。

---

## 2. 上一轮（移除更新 + 版本号 + 两个能力点，5 个提交）

| 提交 | 内容 |
|---|---|
| `f2517d7` | `versionCode = 10000`、`versionName = 1.81`：上游已到 184 且还在涨，10000 是四位底，之后每次发版在底上加，官方包再也盖不回来 |
| `e4dd5fb` | 移除应用内更新：删 `CcPage.Update`、`UpdatePage`、面板打开时的版本检查、"有新版"行、`update/` 整个包、`REQUEST_INSTALL_PACKAGES` 与只给 APK 用的 FileProvider、`check_update`/`update_test` 两个调试开关；底部版本号改读 `BuildConfig.VERSION_NAME` |
| `cebeac3` | 补删 `LegacyUpdateStorageTest`（删 `update/` 时漏下的一个测试，导致单测编译不过） |
| `0e3dfeb` | 天气：城市搜索支持全称与简称（`cities-cn.tsv` + `Cities.kt` + `Weather.kt` 取到 2.27） |
| `40c7c91` | 屏保/首页位图走显存：`SmoothCorners.kt`（`frozenDisplay`、掩码改 `ALPHA_8`）+ `Images.kt` |

验收：`compileStandardDebugKotlin` 通过、单测 **245 个全过**、`assembleStandardRelease` 出包
（3 246 868 字节）。**未在电视上验收。**

### 2.1 本轮（2026-12-09 晚，按指令执行）

| 做了什么 | 落点 |
|---|---|
| 锁前 5 分钟 / 1 分钟提示 | `Parental.untilLockMs` + `parental/LimitNotice.kt`，`ParentalClock` 每秒读额度；悬浮窗覆盖任何前台应用，锁一出就撤 |
| 屏保视觉 | 竖幅照片整幅 + 糊底（`Images.decodeWhole`）、Ken Burns `clipToBounds`/`ModulateAlpha`/`Low`、Lite 跳过推近、时钟按 Home 尺寸排版、地名可关、`saverDrift` 改绘制阶段读、Dolby Vision 起幕 0.4s |
| 内置手机页 | 选 **C**：个性化里的二维码卡片删掉；`assets/web/index.html` 与 `PhoneServer.listen` 保留，老书签仍能打开 |
| T2 拣选 | 14 条里 12 条 `cherry-pick -x` 落地（2 条冲突后按我们的结构改写），2 条不适用：`d337d47`（我们的 PIN 仍是最后一行）、`5dd8857`（改动落在我们没有的 Kids 解锁块） |
| T3 拣选 | 取 `9a3bd7c`（光机亮度）；`faa3a93`/`c910cfe`/`f05f411`/`a4ad627` 不取，逐个写在基线文档里 |
| 基线记录 | [UPSTREAM-BASELINE.md](UPSTREAM-BASELINE.md)：`d38f1f5` = 2.27 / 184 |

---

## 3. 屏保 / 壁纸为什么只合了一部分

上游 2.x 把屏保与壁纸重写了一遍，规模：`LiveWallpaper.kt +890/−109`、`Screensaver.kt +192/−58`、
`wallpaper/FilmKeyFrame.kt` 新增 420 行、`ui/wallpaper/WallpaperSheet.kt +367`。

实测"整取"的结果（在 `try/upstream-paper` 分支上试过，已丢弃）：编译报 20+ 条未解析引用，
全部指向 2.x 才有的东西——

- `AerialSettings` 新键：`screensaverCaption`、`saverPicture`、`photoMinutes`、`Sleep`、`skip`；
- 新组件/新文件：`WallpaperFocus`、`FilmAfterInput.kt`、`LatestBringIntoView`、`smoothBorder/smoothCut`；
- kids 那套：`Restricted`、`RestrictedKind`、`KidsTime.DAY_MINUTES`、`kids_h/kids_m` 文案。

也就是说：**屏保/壁纸的 UI 与 kids 模式、2.x 的设置键绑在一起**，整取等于把第 1 节刚决定
不要的那套一起拖进来，还要重写我们的 `HomeChrome`/`HomeScreen`。所以按"能力点"取：

| 能力 | 取法 | 状态 |
|---|---|---|
| 城市全称/简称搜索 | 数据表 + `Cities.kt` + `Weather.kt` | 已合 |
| 位图显存化、掩码 `ALPHA_8`、用完 recycle | `SmoothCorners.kt` + `Images.kt` | 已合 |
| 天气"有网就读、没网留旧值" | `Weather.kt` | 已合 |
| 静帧兜底（取不到帧时不黑屏） | `FilmKeyFrame.kt` 依赖 `ScreensaverVideos` 与 `LiveWallpaper` 的重写 | 未取，属 T3 |
| 屏保时钟排版 / 大时钟字距 | `cba1725` + `e72f6ea` | 已合（T2 拣选） |
| 屏保地名开关 | 新键 + 五语文案，手写 | 已合（`screensaverCaption`） |
| 竖幅照片整幅显示 | `Images.decodeWhole` + `Wallpapers.saverPicture` | 已合 |
| 照片屏保的 Ken Burns / 位图 | `clipToBounds`、`ModulateAlpha`、`Low`、`frozenDisplay`、Lite 跳过 | 已合 |
| 照片屏保全屏时首页停画 | `Screensaver`/`HomeScreen` 交界 | 未取，属 T3 |

---

## 4. 内置手机页：不能整体剥离（这是结论，需要你定）

`app/src/main/assets/web/index.html` + `wallpaper/PhoneServer.kt` 不是"家长设置页"，它是电视
**唯一的手机个人化入口**，页面上的三段是：首页（应用/输入源/布局）、外观（壁纸、照片与视频上传、
屏保）、更多（焦点、天气、设置开关、PIN）。我们的 `tvparent.vibedemo.cn` 只负责家长与做题。

所以"剥离内置页"实际等于失去：**手机传照片/视频当壁纸**（你自己的「我的照片」就走这条）、
手机改布局/屏保、手机改 PIN。三个选项：

- **A（推荐，1 天）**：页面瘦身成"只上传"——删首页/外观里的设置项与更多页，保留照片与视频上传；
  设置面全部收回 H5。`PhoneServer` 的写设置接口一并删掉。
- **B（2 天起）**：彻底剥离，把上传搬进我们的 H5（新增 multipart + 存储 + 电视取图），
  这才能说"只有一个手机页"。
- **C（0）**：保留现状，只把电视上指向内置页的入口藏起来（控制中心 → 个性化 里的二维码）。

**2026-12-09 决定选 C。** 个性化面板里的二维码卡片已删除（`PhoneCard` 一并删掉，连二维码
生成也不再做）；`PhoneServer.listen` 仍由 Home 启动时拉起，所以已经存过地址的电脑/手机还能
打开那一页，但电视不再邀请任何人去用它。A/B 都不做：家长与做题只在 `tvparent.vibedemo.cn`，
手机传照片这条路留着但不宣传。

---

## 5. 守护与机型适配：能取的与不能取的

上游 `HomeGuardService` 是重写（+2243/−119），我们的 parental 三件（`LockActivity`、`GateActivity`、
`ConfigReceiver` 的 `parental_*`、`ParentalProbe`）全挂在这些文件上，**整包不取**。可取的按"机型数据 /
独立驱动"分：

- 纯数据：`devices.json` 的机型条目、`aerials.json` 片单、`cities-cn.tsv`（已合）；
- 独立驱动（新文件 + 一处调用）：`system/VidaaBacklight`、`HisenseLaserPanel`、`TianciBacklight`、
  `ChanghongSettings`、`WhaleyBoot/Cec`、`XgimiBoost`、`JamdeoBinder` 等——它们只被 `SystemState`
  调，不碰 parental；
- 诊断增强：`ConfigReceiver` 里的 `diag_*`、`selftest.sh` 的读取方式；
- 不取：`KidsWatch`、`Restricted`、`KidsMode`、`UsageFront`、`Updates`。

---

## 6. 可安全拣选的提交清单（按冲突度）

统计口径：`git log --reverse a4df8c5..upstream/main` 702 个提交里，改动文件与我们改过的 368 个
文件**零交集**的有 153 个；其中非纯文档、且补丁能 `git apply --check --3way` 通过的有 **94 个**。
以下是其中值得取的，按"能不能直接 pick"分级。

### T2 — 可直接 pick（文件不冲突、补丁可应用）

状态：**2026-12-09 已执行**，逐条 `git cherry-pick -x`。

| 提交 | 内容 | 结果 |
|---|---|---|
| `f39a5a2` | 每日照片按 Bing 的 UTC 起算，不按中国日期 | 取 |
| `cba1725` | 屏保时钟按 Home 尺寸排版再缩放 | 取 |
| `e72f6ea` | 大时钟的切口与字距 | 取 |
| `861475e` | 文件夹：把焦点磁贴整行带进视野 | 取（保留我们的 `moving`/`appearDelayMs`，只加 `showRow(r)`） |
| `dfeba22` | 个性化：左右键在一行两端不串行 | 取（我们的 `Chip` 多一个 `onFocused`，两处一起改写） |
| `59eabde` | 个性化：说明跟随焦点选项 | 取（去掉 `Sleep` 那一支） |
| `d337d47` | 个性化：PIN 与 kids 行不再滚到底 | **不取**：我们 PIN 仍是最后一行，「滚到底」是为了把它下面的说明带进视野 |
| `2672c71` | 应用列表补「电视商城」（`com.xiaomi.mitv.shop`） | 取（我们的 `UNLISTED_ENTRIES` 只保留电视商城这一条） |
| `157ec3a` | 小米 `xiaomi_picture_backlight` | 取 |
| `8a48c67` | `devices.json`：VIMGO C1 Pro 忽略系统亮度 | 取（只加 VIMGO 一条） |
| `2ee442a` | 诊断：守护缺用量统计/监听时说出来 | 取 |
| `060bd7e` | 诊断：打印 TCL 开机设置 | 取（`ARCHITECTURE.md` 那段落按上游改写） |
| `a4ad627` | 静帧：回落到电视列出的任意 AOSP 软解 | **不取**：我们没有 `FilmKeyFrame.kt` |
| `e468dce` | 上传照片按长边采样解码 | 取 |
| `5dd8857` | 手机页：PIN 空着点「解锁」把光标放进去 | **不取**：改动落在内置页的 Kids 解锁块，我们没有；入口已按 C 收起 |

### T3 — 要一并改我们的文件，或需真机

| 提交 | 依赖 | 结果 |
|---|---|---|
| `f05f411` 苹果航拍走 HTTPS（安卓 5/6） | 2.x 的 `AerialStream`（+289） | 不取：我们的 `aerialsOverHttp` 在 5/6 上直接走 HTTP，效果等价 |
| `faa3a93` 海信系统磁贴的底板 | 2.x 的 `TileArt`/`TileRecipes`（`keepsOwnArt`） | 不取：磁贴链是分叉过的，且没有 VIDAA 机型 |
| `9a3bd7c` 坚果/微果光机亮度 | 新的 `Brightness` 分层 | **取**：`JmgoDlp` 随提交进来，`ChanghongPicture` 那支不要 |
| `c910cfe` 停下的影片取一张图 | `FilmKeyFrame` | 不取：同上 |
| 屏保时钟/地名开关 | 新键 + 五语文案 | **手写**：`screensaverCaption`，一行设置 + 五语文案 |

### 永不取

`KidsWatch` / `Restricted` / `KidsMode`（与 Parental 语义相反）、`update/*`（已删）、
`LiveWallpaper` / `Screensaver` 重写（依赖 kids 与 2.x 设置键）、`HomeGuardService` 重写。

---

## 7. 复现"哪些提交可以拣"

```bash
git remote add upstream git@github.com:pengchujin/aerial-tv.git 2>/dev/null
git fetch upstream main
python3 - <<'PY'
import subprocess
def sh(c): return subprocess.run(c,shell=True,capture_output=True,text=True)
ours=set(sh("git diff --name-only a4df8c5 HEAD").stdout.split())
commits=sh("git log --reverse --format=%h a4df8c5..upstream/main").stdout.split()
doc=("docs/","site/",".github/","README","notes/","local/","LICENSE","AGENTS","CLAUDE","FONT-")
for c in commits:
    files=[f for f in sh(f"git show --name-only --format= {c}").stdout.split() if f]
    if not files or (set(files)&ours): continue
    if not [f for f in files if not f.startswith(doc)]: continue
    d=sh(f"git show --format= {c}")
    if subprocess.run("git apply --check --3way -",shell=True,input=d.stdout,capture_output=True).returncode==0:
        print(c, sh(f"git log -1 --format=%s {c}").stdout.strip()[:90])
PY
```
