# 说在前面

这个项目是一天我在群里”喝大了“想出来的，需要制作地图区划的时候自己抠图很不方便，于是就想做这个项目
代码全是deepseek写的，4.1 Flash（max），我不敢相信现在的AI是如此强大

# CGAZ 行政区交互选区 → 总轮廓 PNG

基于 **PyQt5 + geopandas / shapely** 的交互式地图选区工具，界面采用 **Windows 95 / VC++ 6.0 经典风格**
（系统默认宋体 8pt、直角、Win9x 3D 边框）。先按 ADM1 粗选一级行政区，继续后在其范围内勾选
ADM2 二级行政区，最后把所选区块的**并集总轮廓**导出为 PNG。

## 运行

### 方式一：EXE（推荐）

双击 `run_exe.bat`，或直接运行 `CGAZMap.exe`（可放在项目根目录，也可放在 `bin\` 下）。

程序会自动在 **EXE 所在目录** 和 **上一级目录** 中查找：

```
ADM1\geoBoundariesCGAZ_ADM1.shp
ADM2\geoBoundariesCGAZ_ADM2.shp
```

因此下面两种布局都可以：

```
项目根目录\                    项目根目录\
    map.py ...                     map.py ...
    ADM1\                          ADM1\
    ADM2\                          ADM2\
    CGAZMap.exe                    bin\CGAZMap.exe
```

无需安装 Python。onefile EXE 首次启动需要解压几秒钟。

### 方式二：源码（Python 3.14）

```bat
run.bat
```

或：

```bat
"C:\Users\renzh\AppData\Local\Programs\Python\Python314\python.exe" map.py
```

依赖见 `requirements.txt`（PyQt5 5.15、geopandas 1.2、shapely 2.2、pyogrio 0.13、numpy、pandas、pyproj）。

## 自动下载官方数据

启动页提供 **「自动下载官方数据（约 250 MB）」** 按钮，菜单「文件 → 自动下载官方 CGAZ 数据…」
也可随时使用：

- 从 geoBoundaries 官方 GitHub 仓库下载 CGAZ ADM1（约 99 MB）与 ADM2（约 149 MB）ZIP；
- 自动校验、解压到 `ADM1/`、`ADM2/`（位置与当前程序布局一致），并写入 `DATA_SOURCE.txt` 署名文件；
- 支持取消；已存在的 shapefile 会被覆盖；
- 需要网络，下载解压约需 1–2 分钟（视网速）。

**数据许可**：geoBoundaries CGAZ 使用 **CC BY 4.0 / ODbL**，允许下载、使用与再分发，
但**必须署名 geoBoundaries**。详见下方「数据来源与许可」。

手动下载地址：<https://www.geoboundaries.org/globalDownloads>

## 界面预览

| 阶段 1 · ADM1 粗选 | 阶段 2 · ADM2 细选 |
| --- | --- |
| ![阶段1](docs/02_stage1.png) | ![阶段2](docs/03_stage2.png) |

| 导出设置（Windows 另存为 + 实时预览） | 导出示例（4K，透明背景） |
| --- | --- |
| ![导出对话框](docs/04_export_dialog.png) | ![示例](docs/sample_outline_4k.png) |

## 使用流程

1. **阶段 1 · ADM1 粗选**
   - 左键单击地块：勾选 / 取消
   - **按住鼠标右键拖动**：快速框选多个地块
   - **Shift + 右键拖动**（或 Ctrl + 右键拖动）：取消框选
   - 右侧勾选树可按国家批量勾选，支持搜索
   - 选好后点「继续选择 ADM2 →」
2. **阶段 2 · ADM2 细选**
   - 自动缩放到所选一级行政区，地图上仅显示这些区域内的 ADM2 候选
   - 地图左键勾选、右键拖动框选，或右侧勾选树勾选
   - 左侧列表实时显示已选区：`序号 | ADM0 | ADM1 | ADM2`
   - 地图上的数字徽标与列表序号一致（**导出的 PNG 不包含序号**）
3. **导出总轮廓**
   - 点「导出总轮廓 PNG…」→ 弹出 **Windows 系统“另存为”对话框**，由您选择保存位置
   - 可选分辨率（FHD / 2K / 4K / 5K / 8K / 方形 / 自定义，最高 16384px）
   - 颜色系统：**黑、蓝、青、橙、红、绿、紫、彩虹、自定义**
   - 是否填充 + 填充透明度（0–100%），导出图为带 Alpha 通道的 PNG
   - **轮廓平滑度滑条**：0% = 原始细节，100% = 强力平滑（小岛细节会保留）
   - 可选背景（透明 / 白色 / 深色）、轮廓线宽，右侧实时预览
   - 导出成功后可直接「打开图片」或「打开文件夹」

## 快捷键

| 键 | 功能 |
| --- | --- |
| 左键单击 / 右键拖动 | 勾选 / 框选多选 |
| Shift（或 Ctrl）+ 右键拖动 | 取消框选 |
| 左键或中键拖动、滚轮 | 平移 / 缩放 |
| F | 适应全图 |
| S | 缩放到已选区域 |
| Ctrl+E | 导出轮廓 PNG |
| Ctrl+B | 显示 / 隐藏右侧勾选面板 |
| Ctrl+R | 重新加载数据 |
| Delete | 从左侧列表移除选中行 |

## 文件结构

```
map.py            主程序（界面、两阶段流程、导出对话框、数据下载流程）
map_canvas.py     交互地图画布（投影、绘制、点选、右键框选、序号徽标）
geo_model.py      shapefile 加载、几何简化、ADM2→ADM1 空间归属、空间索引
export_png.py     并集轮廓计算、平滑处理与 PNG 渲染
download_data.py  geoBoundaries CGAZ 官方数据下载/解压（含署名文件）
path_utils.py     shapely → QPainterPath 的公共辅助
iso_names.py      ISO3 → 英文国家名离线映射
run.bat           源码版启动（Python 3.14）
run_exe.bat       打包版启动
build_exe.bat     重新打包 EXE（PyInstaller）
requirements.txt  依赖版本
assets\app.ico    程序图标
docs\             界面截图与导出示例
output\           默认 PNG 输出目录（另存为对话框默认位置）
ADM1\ ADM2\       地图数据（体积大，不要提交到 GitHub）
```

## 重新打包 EXE

修改代码后双击 `build_exe.bat` 即可用 PyInstaller 重新生成 `CGAZMap.exe`
（需要 Python 3.14 环境、`pyinstaller` 及上述依赖）。

## 数据来源与许可

- **数据**：geoBoundaries CGAZ（Comprehensive Global Administrative Zones），
  William & Mary geoLab。
- **许可**：**CC BY 4.0 / ODbL**，允许商业与非商业使用、再分发，但**必须署名**。
- **署名要求**：在使用该数据的网站、应用或成果中注明 “geoBoundaries” 并链接
  <https://www.geoboundaries.org/>。本程序的「关于」、下载确认框及 `DATA_SOURCE.txt`
  均已包含署名信息。
- **引用**：Runfola, D. et al. (2020). geoBoundaries: A global database of political
  administrative boundaries. *PLOS ONE*, 15(4), e0231866.
  <https://doi.org/10.1371/journal.pone.0231866>
- 官方仓库：<https://github.com/wmgeolab/geoBoundaries>

## GitHub 环境搭建与上传建议

1. **开发环境**
   ```bat
   py -3.14 -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   pip install pyinstaller
   python map.py
   ```
2. **数据不要提交**：`ADM1/`、`ADM2/` 共约 370 MB，且属于第三方数据（CC BY 4.0）。
   建议在仓库 `.gitignore` 中加入：
   ```gitignore
   ADM1/
   ADM2/
   output/
   bin/
   build/
   __pycache__/
   *.pyc
   *.log
   DATA_SOURCE.txt
   ```
   用户克隆后点击「自动下载官方数据」即可获取数据。
3. **EXE 可选**：若想提供免安装版本，建议把 `CGAZMap.exe` 作为 **GitHub Release 附件**
   上传，而不要提交进仓库。
4. **上传步骤（由你执行）**
   ```bat
   git init
   git add .
   git commit -m "CGAZ 行政区交互选区工具"
   git branch -M main
   git remote add origin https://github.com/<你的用户名>/<仓库名>.git
   git push -u origin main
   ```
5. `README.md`、`docs/` 截图、`assets/app.ico` 可以正常提交。

## 说明

- 两个 shapefile 约 370 MB，首次加载约 10 秒（后台线程 + 进度提示）。
- 地图显示几何在加载时做了简化以保持交互流畅；导出轮廓使用原始几何，质量不受影响。
- 轮廓平滑使用“拓扑简化 + 圆形缓冲区开闭运算”，保证结果始终为有效多边形，小岛不会被抹掉。
- 官方当前 CGAZ 数据约为 ADM1 3224 / ADM2 49349 个要素；程序按实际数据动态处理，不写死数量。
- 默认最多支持 16384 px 边长输出；8K 输出约需 2 秒。
