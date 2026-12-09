# 我们对标的上游基线

2026-12-09 记录。这份文件是**唯一的口径来源**：以后说「对标上游」指的是下面这一个提交，
不是「最新版」，也不是「大致相当于 2.x」。

| | 值 |
|---|---|
| 仓库 | `https://github.com/pengchujin/aerial-tv`（remote 名 `upstream`） |
| 对标提交 | `d38f1f5924c978943f5fd39dc6eb9db534dd3493`（短 `d38f1f5`） |
| 上游版本 | **2.27**，`versionCode 184`（同 tag 另有 Lite 1.48 / 50） |
| 提交时间 | 2026-12-08 11:17:59 +0800 |
| 分叉点 | `a4df8c595ecaa117295be991a1599a04b93ae06b`（短 `a4df8c5`）= Release 1.69 / versionCode 85，2026-10-29 |
| 分叉时本仓库首个提交 | `b61f880`（2026-11-11），整树等同 `a4df8c5` |
| 本仓库当前 | `1.81`，`versionCode 10000` |

## 为什么 versionCode 是 10000

上游还在涨（184 且未到顶）。官方包的签名与本机 debug 密钥不同，正常覆盖不了，但一旦哪天
签名对得上，Android 只按 versionCode 判新旧：`99 < 184`，官方包会直接盖掉我们的功能。
10000 是四位底，之后每次发版在底上加，官方包再也盖不回来。

## 规模（`a4df8c5..d38f1f5`）

- 上游走了 **702 个提交 / 291 个文件**；
- 我们这边 **160 个提交 / 368 个文件**；
- **25 个文件两边都改过**（`MainActivity`、`HomeGuardService`、`SystemState`、`HomeScreen`、
  `ControlCenter`、`ConfigReceiver`、五份 `strings.xml` 等）——这 25 个就是「不能 merge、
  只能按功能重放」的部分。

## 这次从基线上取下来的

逐条 `git cherry-pick -x`，保留上游提交号可追溯；冲突处按我们的分叉结构改写。

| 上游提交 | 内容 |
|---|---|
| `f39a5a2` | 每日照片按 Bing 的 UTC 起算（`DailyDates.kt`），新照片当天就来 |
| `cba1725` | 屏保时钟按 Home 尺寸排版再缩放，接手上不跳字 |
| `e72f6ea` | 大时钟的切口与字距，取 `Type.Clock` 时不再散开 |
| `e468dce` | 上传照片按长边采样解码，大图不炸内存 |
| `861475e` | 文件夹把焦点磁贴整行带进视野 |
| `157ec3a` | 小米 `xiaomi_picture_backlight`，27U 类固件的亮度条 |
| `dfeba22` | 个性化：左右键在一行两端不串行（Chip/ActionChip/PIN/屏保行） |
| `59eabde` | 个性化：说明跟随焦点选项（`hintOf`、`SettingRow` 焦点内更新） |
| `060bd7e` | 诊断：打印 TCL 的开机进入设置 |
| `2ee442a` | 诊断：守护缺用量统计 / 监听时说出来 |
| `2672c71` | 应用列表补「电视商城」（`com.xiaomi.mitv.shop`） |
| `8a48c67` | `devices.json`：VIMGO C1 Pro 忽略系统亮度 |
| `9a3bd7c` | 坚果 / 微果光机的光机亮度（`JmgoDlp`） |

另有三处**没有以提交形式取、按能力点手写**：

- 屏保竖幅照片整幅显示（`Images.decodeWhole` / `fitWhole` + `Wallpapers.saverPicture`），
  上一轮随显存位图一并落地；
- 屏保地名的开关（`AerialSettings.screensaverCaption`，上游 `d5a3473` 的一半，我们手写）；
- 屏保 Ken Burns 的收边、`ModulateAlpha`、Lite 跳过，及 Dolby Vision 起幕 1.5s → 0.4s。

锁前 5 分钟 / 1 分钟提示是按上游 `KidsWatch.warnIfDue` 的**思路**重写在我们自己的
`ParentalClock` 上（`Parental.untilLockMs` + `LimitNotice`），不取上游代码：上游那套挂在
Kids 模式与 `Restricted` 上，与我们的 Parental 语义相反。

## 这次明确不取的，以及为什么

| 上游 | 不取的原因 |
|---|---|
| `a4ad627` 关键帧回落 AOSP 软解 | 我们没有 `FilmKeyFrame.kt`，取图走 `MediaMetadataRetriever`，另一条路 |
| `c910cfe` 停下的影片取一张图 | 同上，依赖 `FilmKeyFrame` |
| `faa3a93` 海信系统磁贴底板 | 依赖 2.x 的磁贴绘制链（`TileArt`/`TileRecipes`/`keepsOwnArt`），我们这套是分叉过的；且手上没有 VIDAA 机型 |
| `f05f411` 苹果航拍 HTTPS（安卓 5/6） | 依赖 2.x `AerialStream` 整套重写（自带 Apple 根证书）。我们 `aerialsOverHttp` 在 5/6 上直接走 HTTP，效果等价 |
| `5dd8857` 手机页 PIN 空着点解锁 | 改动落在内置页的 Kids 解锁块里，我们没有那块；页面入口已按 C 收起 |
| `AerialSet` + 影片整片落盘 | 依赖 2.x `AerialStream` 的 keep/evict 层（+289 行）。只取 `AerialSet` 会把屏保从「114 部随机」缩成「3 部轮换」，反而更少 |
| `update/*`、`REQUEST_INSTALL_PACKAGES` | 应用内更新整体移除（2026-12-09） |
| `KidsWatch` / `Restricted` / `KidsMode` / `Standby` | 与我们的 Parental 限时体系语义相反，永不取 |

## 复现

```bash
git remote add upstream git@github.com:pengchujin/aerial-tv.git 2>/dev/null
git fetch upstream main
git log -1 --format='%H %ci %s' d38f1f5      # 基线仍应是这一条
```

逐个验证某个上游提交在我们树上能不能干净应用：

```bash
git show --format= <commit> > /tmp/p.patch
git apply --check --3way /tmp/p.patch
```

## 下次对标怎么做

1. `git fetch upstream main`，把新的基线提交与版本写进本文件第一张表（**覆盖**，不追加）；
2. 先跑一遍 `docs/UPSTREAM-2.x-评估与拣选.md` 第 7 节的脚本，拿到「文件零交集且补丁可应用」
   的清单；
3. 按时间顺序 `cherry-pick -x`，冲突处按我们的分叉结构改写，**不要**为了少改去动我们已经
   定型的语义（Parental 限时、锁屏、账号）；
4. `compileStandardDebugKotlin` + 单测 + `assembleStandardRelease`，再上电视验收；
5. 把「取了哪些 / 没取哪些 / 为什么」补进本文件，并在当天的工作记忆里留一行。
