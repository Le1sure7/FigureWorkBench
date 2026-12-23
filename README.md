<h1>FigureWorkbench 手办照片库</h1>

<p>Windows 11 本地手办摄影后期工具 · 0.4.0 · x64</p>

<p>0.4.0 新增可手调的 AI 自动后期与景深、Apple 景深导入、修改前另存提示，以及字号和图片缩放快捷操作。</p>

<p>用 iPhone 拍摄手办后，可以在同一处查看原片和 Apple 编辑记录，检查曝光和景深，局部调整暗部、高光与质感，再交给 Photoshop 精修。没有 Photoshop 也可以完成本地导出。应用使用 CPU，处理时不上传图片，不需要登录或 API 密钥。</p>

<h2>快速启动</h2>

<p><strong>Windows 免安装版</strong>　将 <code>FigureWorkbench-0.4.0-Windows-x64.zip</code> 完整解压到一个空文件夹，双击第一层的 <code>FigureWorkbench.exe</code>。无需安装 Python。请保留旁边的 <code>_internal</code> 和 <code>licenses</code> 文件夹，单独复制 EXE 无法运行。此版本未签名。</p>

<p><strong>源码版</strong>　仅供开发使用。安装 64 位 Python 3.12 和 <a href="https://docs.astral.sh/uv/">uv</a>，解压源码包，双击 <code>启动照片库.exe</code>。首次启动会用 uv 按锁文件准备本地环境，可能需要联网。也可在源码目录打开 PowerShell 运行以下命令。</p>

<pre><code class="language-powershell">uv sync --locked --python 3.12
uv run --locked python -m photo_workbench
</code></pre>

<p>默认工作区为 <code>%LOCALAPPDATA%\FigureWorkbench\工作区</code>，保存照片索引和本地工程。默认成品目录为 <code>%USERPROFILE%\Pictures\FigureWorkbench</code>。首次启动不会扫描磁盘。应用支持中文路径。</p>

<h2>从照片到成品</h2>

<p>照片库、编辑器和 PS 导出窗口都可最大化和最小化。按 <kbd>Ctrl</kbd> 加 <kbd>+</kbd> 或 <kbd>-</kbd> 调整本次运行的界面字号，<kbd>Ctrl + 0</kbd> 还原。鼠标位于图片上时，按住 <kbd>Ctrl</kbd> 滚动滚轮缩放图片，双击恢复适应窗口。查看原始像素可用照片库的「1∶1」。</p>

<ol>
  <li><strong>导入。</strong> 选择「打开文件夹」或「打开照片」。支持 HEIC、HEIF、JPEG 和 PNG。将同名 AAE 与原片放在一起。在版本列表切换原片与 Apple 编辑版。同名候选较多时可用「设为原片」指定。</li>
  <li><strong>检查画面。</strong> 从「分析与后期」查看主体蒙版、亮暗部、噪声和锐度提示。景深评分分为 A 建议、B 轻微、C 保留原样。默认不采用额外景深。可直接跳到后期或导出。</li>
  <li><strong>本地 AI 修图。</strong> 从首页点击「AI 修图」，或在编辑器点击「一键 AI 修图」。程序识别主体，调整局部暗部、高光、细节和背景噪声，同时在「后期」页启用色彩调整，按画面计算曝光、色阶、对比度等参数。只有足够多的近中性区域可供参考时才校正偏色。按住看原片，松开看合成预览。点击「微调后期参数」可继续拖动滑块或输入数值。AI 局部效果和后期色彩可分别关闭。</li>
  <li><strong>保留已有修改。</strong> 检测到当前编辑器已有调整时，可选「另存工程后继续」「直接覆盖」或「取消」。另存会在工作区的「工程」目录创建独立副本，保存失败会停止操作。AI 会替换当前色彩与 AI 局部设置，保留手调景深、手绘蒙版、局部增强和污点修复，不会改写原片或已有工程文件。</li>
  <li><strong>AI 景深。</strong> 识别主体后，优先使用通过对齐检查的 Apple 视差，否则用主体蒙版估计。根据边缘、背景纹理和已有虚化决定是否启用。可在 AI 页切换景深或点「微调景深」。主体无法可靠分离时仅调色。如有已启用的 Apple 光圈记录，原片可按该设置启用虚化。已渲染的 JPG 建议先比较原片，避免叠加。</li>
  <li><strong>导入 Apple 景深。</strong> 将同名 HEIC 或 HEIF 原片、AAE 和 JPG 放在一起，一键修图会查找对应视差。也可从「景深 → 导入 Apple 景深」选择原片或配套 AAE。导入时核对画面、比例和视差对齐，检查失败时不替换现有设置。在顶部切换到「Apple 视差图」检查。工程会保存验证过的相对视差副本和当前参数。</li>
  <li><strong>保护细节。</strong> 在「景深」页选择保护笔刷，覆盖眼睛、发丝、透明件、底座文字等区域。可撤销或重做笔刷。AI 显著性图与手工主体蒙版分别保存。如需用于景深，点「将 AI 范围用作景深主体」，再修正边界。启用虚化之前检查细线之间的空隙。设定焦点需要有效的对齐视差。</li>
  <li><strong>后期。</strong> 独立启用色彩调整、局部增强或背景污点修复。局部增强及修复笔刷在「景深」页。修复限小块背景。右侧参数可滚动、滑动或直接输入数字。保存本地工程后，选择同一原片并打开对应的 <code>recipe.json</code> 即可恢复。</li>
  <li><strong>导出。</strong> 在「导出」页点击「导出本地成品」。JPEG 默认质量 98、4:4:4 采样，透明处铺白。PNG 和 TIFF 支持透明通道。默认保留完整显示像素尺寸，按需限制最长边。每次导出使用新目录，保留原片和 AAE。</li>
</ol>

<h2>Photoshop 往返</h2>

<ul>
  <li>选中照片，打开「PS 精修与导出」。程序按原片 SHA-256 查找交接包，多个结果取最近保存的一个。也可手动选择 PSD。只有经过你选择的文件才会手动关联。</li>
  <li>已有 PSD 点「在 PS 中编辑」。要带入当前应用里的 AI 修图和蒙版，请从编辑器点「PS 精修与导出 → 新建分层工程」。旧 PSD 保持独立。程序会尝试将新生成的脚本交给 Photoshop。如未自动建档，点「查看工程目录」，在 Photoshop 的「文件 → 脚本 → 浏览」中运行本次生成的 <code>Build-PSD.jsx</code>。仅运行来自可信来源的脚本。</li>
  <li>原图层锁定。主体蒙版和试验景深层可独立显示，修复、局部细节和背景降噪按设置生成。启用 AI 时增加带蒙版的 <code>AI Retouch</code> 层。Basic Adjustment 将曝光、对比度近似映射到亮度与对比度，Final Color 为曲线层。其他本地色彩参数未逐项映射，精修时请参考 <code>reference.png</code>。</li>
  <li>PS 按 <strong>Ctrl+S</strong> 后等待预览刷新。另存后重新选择 PSD。没有兼容合成图时，另存 PSD 并勾选「最大兼容性」。保存失败可查看 <code>photoshop-run.log</code>。建档脚本在重开、图层、蒙版存在性及编辑开关检查通过后写入 <code>photoshop-verified.json</code>。</li>
  <li>选择「导出 PS 成品」，使用已保存的可见合成画面，保留 PS 裁剪和画布尺寸，不再叠加本地调整。支持 RGB 8 或 16 位、有合成图、不超过 8000 万像素的 PSD。普通成品为 8 位 sRGB。需要保留位深和可编辑图层时请选择 PSD 副本。未保存的 PS 编辑无法读取。</li>
  <li>自动查找 Program Files 下 Adobe 目录及 Windows 注册的 Photoshop 路径。其他安装目录可以设置环境变量。以下示例只影响当前终端启动的程序。</li>
</ul>

<pre><code class="language-powershell">$env:FIGURE_PHOTOSHOP = 'D:\Apps\Adobe Photoshop 2024\Photoshop.exe'
$env:FIGURE_OUTPUT = 'D:\PhotoExports'
.\FigureWorkbench.exe --workspace 'D:\FigureCache' --source 'D:\Photos\Figures'
</code></pre>

<h2>实现方法</h2>

<table>
  <thead>
    <tr>
      <th>模块</th>
      <th>主要方法与边界</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><code>catalog.py</code>、<code>aae.py</code></td>
      <td>用 SQLite 保存路径及版本选择，按目录、同名和 IMG_E、IMG_O 规则关联。解析 plist、压缩载荷和可读的 JSON 字段，未知项单独列出。</td>
    </tr>
    <tr>
      <td><code>imaging.py</code>、<code>heif_container.py</code></td>
      <td>Pillow 与 pillow-heif 解码、处理方向和 ICC，检查 HEIF 辅助项，区分相对视差与 HDR 增益图。</td>
    </tr>
    <tr>
      <td><code>analysis.py</code></td>
      <td>GrabCut 与边界种子得到普通主体候选，用边缘支持率、背景纹理、细小结构、已有分离度等估算景深收益，曝光和白平衡提示仅作参考。</td>
    </tr>
    <tr>
      <td><code>ai_retouch.py</code></td>
      <td>校验 ONNX 权重，OpenCV DNN 用 CPU 推理 320 × 320 显著性图。亮度引导细化软边，统计可信主体和背景的分位数及高频残差，再估计局部调整量。分块限制增益，尽量保持 RGB 比例，保护区和不确定边界降低或屏蔽调整。</td>
    </tr>
    <tr>
      <td><code>depth.py</code></td>
      <td>先验证内嵌视差方向、对齐与分离，失败时使用蒙版近似。在线性光空间用圆盘核、多级半径与背景权重归一化合成，边缘变化较大时降强度。</td>
    </tr>
    <tr>
      <td><code>postprocess.py</code>、<code>project.py</code></td>
      <td>组合可关闭的局部调整，写入参数、蒙版、算法版本、来源和成品哈希。恢复时验证原片。</td>
    </tr>
    <tr>
      <td><code>handoff.py</code>、<code>photoshop/</code></td>
      <td>建立分层工作副本与灰度蒙版。JSX 在 PS 中通过「应用图像」写入蒙版通道，保存并重开 PSD。附带备用 UXP 脚本。</td>
    </tr>
    <tr>
      <td><code>ps_output.py</code>、<code>ps_dialog.py</code></td>
      <td>监测保存时间和文件身份，使用 psd-tools 读取内嵌合成图，通过 ICC 转换到 sRGB。导出前核对哈希，拒绝过期预览。</td>
    </tr>
    <tr>
      <td><code>desktop.py</code>、<code>editor.py</code></td>
      <td>PySide6 桌面界面，缩略图、模型推理和原尺寸导出使用后台任务。右栏较窄时可纵向滚动。</td>
    </tr>
  </tbody>
</table>

<h3>模型、限制和隐私</h3>

<p>随包包含 <a href="https://github.com/xuebinqin/U-2-Net">U²-Netp</a> 小型显著性模型，约 4.6 MB。模型只估计主体概率。增强由可调的图像处理算法完成，不生成五官、配件或纹理。精细发丝和透明材料仍需手动判断。模型缺失或校验不通过时不会静默使用其他模型。可从 <a href="https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx">rembg 发布文件</a> 恢复 <code>models/u2netp.onnx</code>，免安装版放在 <code>_internal/models/</code>。SHA-256 为 <code>309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8</code>。</p>

<p>AAE 不含视差像素。程序参考匹配的 DepthEffect 模拟光圈和对焦框，按本地算法近似虚化，无法完整复现 Apple Photos。焦点不可靠时使用主体视差中位数。DNG 仅编目，JPEG 内嵌深度未解析。视差未换算物理距离。HDR 增益图未重建。本地调整使用 8 位 sRGB SDR。原文件保留原有数据。</p>

<p>目录索引、工程、<code>recipe.json</code>、<code>photoshop-export.json</code>、日志和导出文件可能含私人照片、路径和参数。请存放在仓库外。应用不向外部服务发送照片。第三方组件和模型见 <a href="THIRD_PARTY.md">THIRD_PARTY.md</a>。</p>

<h2>测试与构建</h2>

<p>在 Windows 上重新编译源码启动器可使用以下命令。免安装版的主程序由后面的 PyInstaller 构建步骤生成。</p>

<pre><code class="language-powershell">&amp; "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /target:winexe /platform:x64 /codepage:65001 /optimize+ /out:启动照片库.exe /reference:System.Windows.Forms.dll SourceLauncher.cs
</code></pre>

<p>在仓库根目录执行下列命令。自检创建临时测试图、加载 GUI、运行本地模型、导出 PNG、创建 Photoshop 交接文件、读取测试 PSD 并导出 JPEG。它不会启动 Photoshop。报告文件需使用新名称。</p>

<pre><code class="language-powershell">uv run --locked python -m pytest -q
uv run --locked python -m photo_workbench --self-test smoke.json
uv run --locked --group build python build_windows.py
</code></pre>

<p>构建产物在 <code>build/dist/FigureWorkbench/</code>。可用 <code>FIGURE_BUILD</code> 选择新的构建目录。用 PowerShell 等待图形程序完成自检，检查进程退出码和 JSON 中的 passed。可加 <code>--source</code> 指定一张本地手办照片。</p>

<pre><code class="language-powershell">$p = Start-Process -FilePath '.\build\dist\FigureWorkbench\FigureWorkbench.exe' -ArgumentList '--self-test packaged-check.json' -WindowStyle Hidden -Wait -PassThru
$p.ExitCode
Get-Content .\packaged-check.json
</code></pre>
