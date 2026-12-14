from __future__ import annotations

import math

def zscore_formula_html() -> str:
    return """
<div class="formula math-display">
  <math display="block" xmlns="http://www.w3.org/1998/Math/MathML">
    <mi>z</mi>
    <mo>=</mo>
    <mfrac>
      <mrow><mi>x</mi><mo>-</mo><mi>&#x03BC;</mi></mrow>
      <mi>&#x03C3;</mi>
    </mfrac>
  </math>
</div>"""


def vector_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="420" viewBox="0 0 920 420" role="img" aria-label="向量 v=[3,4] 的坐标、方向和长度" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="420" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="352" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <defs><marker id="arrow-vector" markerWidth="9" markerHeight="9" refX="7.5" refY="4.5" orient="auto"><path d="M1.5,1.5 L7.5,4.5 L1.5,7.5 Z" fill="#2f6f73"/></marker></defs>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">例子：一个细胞只看 2 个基因</text>
  <line x1="110" y1="318" x2="390" y2="318" stroke="#c8d4da" stroke-width="3"/>
  <line x1="110" y1="318" x2="110" y2="78" stroke="#c8d4da" stroke-width="3"/>
  <g stroke="#edf2f4" stroke-width="1">
    <line x1="150" y1="78" x2="150" y2="318"/><line x1="190" y1="78" x2="190" y2="318"/><line x1="230" y1="78" x2="230" y2="318"/><line x1="270" y1="78" x2="270" y2="318"/><line x1="310" y1="78" x2="310" y2="318"/>
    <line x1="110" y1="278" x2="390" y2="278"/><line x1="110" y1="238" x2="390" y2="238"/><line x1="110" y1="198" x2="390" y2="198"/><line x1="110" y1="158" x2="390" y2="158"/>
  </g>
  <path d="M110 318 L230 158" stroke="#2f6f73" stroke-width="3.2" stroke-linecap="round" marker-end="url(#arrow-vector)"/>
  <line x1="230" y1="158" x2="230" y2="318" stroke="#d59b55" stroke-width="2.6" stroke-dasharray="8 8"/>
  <line x1="110" y1="158" x2="230" y2="158" stroke="#7c8ed8" stroke-width="2.6" stroke-dasharray="8 8"/>
  <text x="170" y="342" text-anchor="middle" font-size="18" font-weight="600" fill="#415f99">3</text>
  <text x="242" y="244" font-size="18" font-weight="600" fill="#a97722">4</text>
  <text x="238" y="148" font-size="18" font-weight="600" fill="#2f6f73">v = [3, 4]</text>
  <text x="82" y="348" font-size="18" fill="#496879">0</text>
  <text x="410" y="130" font-size="18" font-weight="600" fill="#22313a">这张图能手算：</text>
  <text x="410" y="176" font-size="19" fill="#496879">横坐标 = gene1 表达量 = 3</text>
  <text x="410" y="220" font-size="19" fill="#496879">纵坐标 = gene2 表达量 = 4</text>
  <text x="410" y="264" font-size="19" fill="#496879">长度 = sqrt(3² + 4²) = 5</text>
  <text x="410" y="318" font-size="19" font-weight="600" fill="#2f6f73">方向表示表达模式，长度表示总体强度</text>
</svg>"""


def dot_product_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="420" viewBox="0 0 920 420" role="img" aria-label="内积用逐项相乘再求和表示匹配程度" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="420" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="352" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <defs>
    <marker id="arrow-dot-a" markerWidth="9" markerHeight="9" refX="7.5" refY="4.5" orient="auto"><path d="M1.5,1.5 L7.5,4.5 L1.5,7.5 Z" fill="#2f6f73"/></marker>
    <marker id="arrow-dot-b" markerWidth="9" markerHeight="9" refX="7.5" refY="4.5" orient="auto"><path d="M1.5,1.5 L7.5,4.5 L1.5,7.5 Z" fill="#d59b55"/></marker>
  </defs>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">例子：两个 2 维向量的内积</text>
  <line x1="110" y1="310" x2="390" y2="310" stroke="#c8d4da" stroke-width="3"/>
  <line x1="110" y1="310" x2="110" y2="98" stroke="#c8d4da" stroke-width="3"/>
  <path d="M110 310 L230 230" stroke="#2f6f73" stroke-width="3.2" stroke-linecap="round" marker-end="url(#arrow-dot-a)"/>
  <path d="M110 310 L270 270" stroke="#d59b55" stroke-width="3.2" stroke-linecap="round" marker-end="url(#arrow-dot-b)"/>
  <path d="M176 266 A78 78 0 0 1 190 294" fill="none" stroke="#7c8ed8" stroke-width="2.6"/>
  <text x="238" y="224" font-size="18" font-weight="600" fill="#2f6f73">a = [3, 2]</text>
  <text x="278" y="274" font-size="18" font-weight="600" fill="#a97722">b = [4, 1]</text>
  <text x="182" y="288" font-size="18" font-weight="600" fill="#415f99">夹角较小</text>
  <rect x="430" y="104" width="404" height="190" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="454" y="144" font-size="18" font-weight="600" fill="#22313a">逐项相乘，再求和</text>
  <text x="454" y="190" font-size="19" fill="#496879">a · b = 3×4 + 2×1</text>
  <text x="454" y="232" font-size="19" fill="#496879">a · b = 12 + 2 = 14</text>
  <text x="454" y="274" font-size="19" font-weight="600" fill="#2f6f73">分数越大，表示输入越匹配这个模式</text>
  <text x="88" y="356" font-size="18" fill="#496879">注意：内积受长度影响；余弦相似度才是只看方向。</text>
</svg>"""


def matrix_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="470" viewBox="0 0 920 470" role="img" aria-label="矩阵乘法用一行乘一列得到一个结果" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="470" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="402" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">矩阵乘法：结果中的每个格子 = 左边一行 · 右边一列</text>
  <text x="90" y="124" font-size="18" font-weight="600" fill="#31546b">X</text>
  <text x="332" y="124" font-size="18" font-weight="600" fill="#8a5d21">W</text>
  <text x="610" y="124" font-size="18" font-weight="600" fill="#415f99">X @ W</text>
  <g transform="translate(90,146)" font-size="19" font-weight="600" text-anchor="middle">
    <rect x="0" y="0" width="180" height="120" rx="8" fill="#eef5f5" stroke="#6aa3a0" stroke-width="3"/>
    <rect x="0" y="0" width="180" height="60" fill="#cfe5e3"/>
    <line x1="60" y1="0" x2="60" y2="120" stroke="#6aa3a0" stroke-width="2"/><line x1="120" y1="0" x2="120" y2="120" stroke="#6aa3a0" stroke-width="2"/><line x1="0" y1="60" x2="180" y2="60" stroke="#6aa3a0" stroke-width="3"/>
    <text x="30" y="38">1</text><text x="90" y="38">2</text><text x="150" y="38">0</text>
    <text x="30" y="98">0</text><text x="90" y="98">1</text><text x="150" y="98">3</text>
  </g>
  <text x="292" y="214" font-size="19" font-weight="600" fill="#31546b">×</text>
  <g transform="translate(332,146)" font-size="19" font-weight="600" text-anchor="middle">
    <rect x="0" y="0" width="120" height="180" rx="8" fill="#fff5e8" stroke="#d59b55" stroke-width="3"/>
    <rect x="0" y="0" width="60" height="180" fill="#f8dfbb"/>
    <line x1="60" y1="0" x2="60" y2="180" stroke="#d59b55" stroke-width="3"/><line x1="0" y1="60" x2="120" y2="60" stroke="#d59b55" stroke-width="2"/><line x1="0" y1="120" x2="120" y2="120" stroke="#d59b55" stroke-width="2"/>
    <text x="30" y="38">2</text><text x="90" y="38">1</text>
    <text x="30" y="98">-1</text><text x="90" y="98">0</text>
    <text x="30" y="158">1</text><text x="90" y="158">2</text>
  </g>
  <text x="482" y="214" font-size="19" font-weight="600" fill="#31546b">=</text>
  <g transform="translate(540,146)" font-size="19" font-weight="600" text-anchor="middle">
    <rect x="0" y="0" width="120" height="120" rx="8" fill="#eef0fb" stroke="#7c8ed8" stroke-width="3"/>
    <rect x="0" y="0" width="60" height="60" fill="#ccd4f4"/>
    <line x1="60" y1="0" x2="60" y2="120" stroke="#7c8ed8" stroke-width="3"/><line x1="0" y1="60" x2="120" y2="60" stroke="#7c8ed8" stroke-width="3"/>
    <text x="30" y="38">0</text><text x="90" y="38">1</text>
    <text x="30" y="98">2</text><text x="90" y="98">6</text>
  </g>
  <rect x="690" y="146" width="150" height="120" rx="12" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="710" y="184" font-size="18" font-weight="600" fill="#22313a">左上角：</text>
  <text x="710" y="224" font-size="18" fill="#496879">1×2 + 2×(-1)</text>
  <text x="710" y="256" font-size="18" fill="#496879">+ 0×1 = 0</text>
  <text x="90" y="386" font-size="18" fill="#496879">所以矩阵乘法不是“对应格子相乘”，而是“行和列做内积”。</text>
</svg>"""


def derivative_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="430" viewBox="0 0 920 430" role="img" aria-label="用 f(x)=x² 解释割线和切线斜率" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="430" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="362" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">例子：f(x)=x²，在 x=2 处求导</text>
  <line x1="102" y1="318" x2="430" y2="318" stroke="#c8d4da" stroke-width="3"/>
  <line x1="102" y1="318" x2="102" y2="78" stroke="#c8d4da" stroke-width="3"/>
  <path d="M112 306 C 176 292, 226 262, 266 214 C 304 168, 348 112, 410 82" fill="none" stroke="#2f6f73" stroke-width="3.2" stroke-linecap="round"/>
  <circle cx="266" cy="214" r="10" fill="#2f6f73" stroke="#fff" stroke-width="2.6"/>
  <circle cx="348" cy="112" r="10" fill="#d59b55" stroke="#fff" stroke-width="2.6"/>
  <line x1="238" y1="249" x2="376" y2="77" stroke="#d59b55" stroke-width="3.2"/>
  <line x1="218" y1="260" x2="350" y2="128" stroke="#7c8ed8" stroke-width="3.2"/>
  <text x="246" y="202" font-size="18" font-weight="600" fill="#2f6f73">(2,4)</text>
  <text x="354" y="106" font-size="18" font-weight="600" fill="#a97722">(3,9)</text>
  <text x="182" y="282" font-size="18" font-weight="600" fill="#a97722">割线：h=1</text>
  <text x="300" y="158" font-size="18" font-weight="600" fill="#415f99">切线：h→0</text>
  <rect x="486" y="116" width="336" height="190" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="510" y="154" font-size="19" font-weight="600" fill="#22313a">先看平均变化率：</text>
  <text x="510" y="198" font-size="18" fill="#496879">[f(3)-f(2)] / (3-2)</text>
  <text x="510" y="238" font-size="18" fill="#496879">= (9-4) / 1 = 5</text>
  <text x="510" y="282" font-size="18" font-weight="600" fill="#2f6f73">当 h→0，斜率变成 f'(2)=4</text>
  <text x="86" y="364" font-size="18" fill="#496879">导数就是把“两个点的平均变化率”压缩成“一个点的瞬时变化率”。</text>
</svg>"""


def mse_mle_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="470" viewBox="0 0 920 470" role="img" aria-label="高斯误差假设下 MSE 和 MLE 的关系" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="470" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="402" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">为什么高斯噪声会推出 MSE？</text>
  <rect x="86" y="108" width="748" height="70" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="112" y="151" font-size="18" font-weight="600" fill="#2f6f73">如果误差 e = y - pred 服从高斯分布：p(e) ∝ exp( - e² / 2σ² )</text>
  <g transform="translate(98,216)" font-size="18" text-anchor="middle">
    <text x="0" y="-26" text-anchor="start" font-size="19" font-weight="600" fill="#22313a">两个模型比较</text>
    <rect x="0" y="0" width="310" height="120" rx="10" fill="#eef5f5" stroke="#6aa3a0" stroke-width="2"/>
    <line x1="0" y1="40" x2="310" y2="40" stroke="#6aa3a0" stroke-width="2"/><line x1="0" y1="80" x2="310" y2="80" stroke="#6aa3a0" stroke-width="2"/>
    <line x1="100" y1="0" x2="100" y2="120" stroke="#6aa3a0" stroke-width="2"/><line x1="205" y1="0" x2="205" y2="120" stroke="#6aa3a0" stroke-width="2"/>
    <text x="50" y="27" font-weight="600">模型</text><text x="152" y="27" font-weight="600">误差 e</text><text x="258" y="27" font-weight="600">mean(e²)</text>
    <text x="50" y="67">A</text><text x="152" y="67">[1, -1]</text><text x="258" y="67">1</text>
    <text x="50" y="107">B</text><text x="152" y="107">[3, 0]</text><text x="258" y="107">4.5</text>
  </g>
  <text x="452" y="282" font-size="19" font-weight="600" fill="#31546b">→</text>
  <rect x="510" y="216" width="324" height="120" rx="14" fill="#fff5e8" stroke="#d59b55" stroke-width="2"/>
  <text x="534" y="254" font-size="19" font-weight="600" fill="#8a5d21">平方误差越大</text>
  <text x="534" y="294" font-size="18" fill="#8a5d21">exp( - e² / 2σ² ) 越小</text>
  <text x="534" y="326" font-size="18" fill="#8a5d21">这组数据的似然越低</text>
  <text x="86" y="386" font-size="19" font-weight="600" fill="#2f6f73">所以：最大化高斯似然 ⇔ 最小化误差平方和 ⇔ 最小化 MSE</text>
</svg>"""


def shape_axis_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="430" viewBox="0 0 920 430" role="img" aria-label="shape 和 axis 解释图" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="430" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="362" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">shape 告诉你数组长什么样，axis 告诉你沿哪个方向算</text>
  <text x="104" y="124" font-size="19" font-weight="600" fill="#31546b">X.shape = (3 cells, 4 genes)</text>
  <g transform="translate(110,150)" font-size="18" font-weight="600" text-anchor="middle">
    <rect x="0" y="0" width="280" height="180" rx="10" fill="#eef5f5" stroke="#6aa3a0" stroke-width="3"/>
    <line x1="0" y1="60" x2="280" y2="60" stroke="#6aa3a0" stroke-width="2"/><line x1="0" y1="120" x2="280" y2="120" stroke="#6aa3a0" stroke-width="2"/>
    <line x1="70" y1="0" x2="70" y2="180" stroke="#6aa3a0" stroke-width="2"/><line x1="140" y1="0" x2="140" y2="180" stroke="#6aa3a0" stroke-width="2"/><line x1="210" y1="0" x2="210" y2="180" stroke="#6aa3a0" stroke-width="2"/>
    <text x="35" y="38">1.2</text><text x="105" y="38">0.3</text><text x="175" y="38">2.1</text><text x="245" y="38">0.0</text>
    <text x="35" y="98">0.7</text><text x="105" y="98">1.1</text><text x="175" y="98">0.5</text><text x="245" y="98">3.2</text>
    <text x="35" y="158">2.4</text><text x="105" y="158">0.2</text><text x="175" y="158">1.4</text><text x="245" y="158">0.9</text>
  </g>
  <path d="M96 150 L96 330" stroke="#d59b55" stroke-width="3.2" marker-end="url(#axis-arrow)"/>
  <path d="M110 344 L390 344" stroke="#7c8ed8" stroke-width="3.2" marker-end="url(#axis-arrow)"/>
  <defs><marker id="axis-arrow" markerWidth="9" markerHeight="9" refX="7.5" refY="4.5" orient="auto"><path d="M1.5,1.5 L7.5,4.5 L1.5,7.5 Z" fill="#31546b"/></marker></defs>
  <text x="54" y="246" font-size="18" font-weight="600" fill="#a97722" transform="rotate(-90 54 246)">axis=0：跨细胞</text>
  <text x="190" y="380" font-size="18" font-weight="600" fill="#415f99">axis=1：跨基因</text>
  <rect x="470" y="152" width="320" height="170" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="494" y="190" font-size="19" font-weight="600" fill="#22313a">读数组先问三件事</text>
  <text x="494" y="232" font-size="18" fill="#496879">1. 每一行代表什么？</text>
  <text x="494" y="268" font-size="18" fill="#496879">2. 每一列代表什么？</text>
  <text x="494" y="304" font-size="18" fill="#496879">3. 我要沿哪个 axis 做统计？</text>
</svg>"""


def gradient_vector_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="430" viewBox="0 0 920 430" role="img" aria-label="偏导数组成梯度向量" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="430" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="362" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">偏导数是单个方向的坡度，梯度是所有坡度的清单</text>
  <g transform="translate(94,124)">
    <rect width="210" height="74" rx="14" fill="#eef5f5" stroke="#6aa3a0" stroke-width="3"/>
    <text x="105" y="31" text-anchor="middle" font-size="18" font-weight="600" fill="#31546b">∂Loss/∂w1</text>
    <text x="105" y="58" text-anchor="middle" font-size="17" fill="#496879">只动 w1</text>
  </g>
  <g transform="translate(94,222)">
    <rect width="210" height="74" rx="14" fill="#fff5e8" stroke="#d59b55" stroke-width="3"/>
    <text x="105" y="31" text-anchor="middle" font-size="18" font-weight="600" fill="#8a5d21">∂Loss/∂w2</text>
    <text x="105" y="58" text-anchor="middle" font-size="17" fill="#8a5d21">只动 w2</text>
  </g>
  <g transform="translate(94,320)">
    <rect width="210" height="54" rx="14" fill="#eef0fb" stroke="#7c8ed8" stroke-width="3"/>
    <text x="105" y="35" text-anchor="middle" font-size="18" font-weight="600" fill="#415f99">∂Loss/∂b</text>
  </g>
  <text x="350" y="244" font-size="22" font-weight="600" fill="#31546b">→</text>
  <rect x="430" y="150" width="390" height="168" rx="16" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="454" y="192" font-size="19" font-weight="600" fill="#22313a">梯度向量</text>
  <text x="454" y="238" font-size="19" font-weight="600" fill="#2f6f73">∇Loss = [∂L/∂w1, ∂L/∂w2, ∂L/∂b]</text>
  <text x="454" y="286" font-size="18" fill="#496879">训练时，每个参数都按自己的偏导数更新。</text>
</svg>"""


def sigmoid_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="430" viewBox="0 0 920 430" role="img" aria-label="sigmoid 把任意分数压到 0 到 1" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="430" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="362" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">sigmoid：把模型打分 z 变成概率 pred</text>
  <line x1="110" y1="310" x2="480" y2="310" stroke="#c8d4da" stroke-width="3"/>
  <line x1="110" y1="310" x2="110" y2="100" stroke="#c8d4da" stroke-width="3"/>
  <path d="M120 292 C 210 288, 250 260, 296 208 C 344 154, 386 126, 468 122" fill="none" stroke="#2f6f73" stroke-width="3.2" stroke-linecap="round"/>
  <line x1="110" y1="122" x2="480" y2="122" stroke="#d9e1e5" stroke-width="2" stroke-dasharray="8 8"/>
  <line x1="110" y1="310" x2="480" y2="310" stroke="#d9e1e5" stroke-width="2" stroke-dasharray="8 8"/>
  <text x="84" y="128" font-size="18" font-weight="600" fill="#496879">1</text>
  <text x="84" y="314" font-size="18" font-weight="600" fill="#496879">0</text>
  <text x="482" y="334" font-size="18" font-weight="600" fill="#496879">z</text>
  <text x="164" y="276" font-size="19" fill="#496879">z 很小 → pred 接近 0</text>
  <text x="296" y="168" font-size="19" font-weight="600" fill="#2f6f73">z=0 → pred=0.5</text>
  <text x="340" y="112" font-size="19" fill="#496879">z 很大 → pred 接近 1</text>
  <rect x="540" y="142" width="300" height="176" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="564" y="184" font-size="19" font-weight="600" fill="#22313a">为什么用它？</text>
  <text x="564" y="226" font-size="18" fill="#496879">分类任务需要 0-1 概率</text>
  <text x="564" y="262" font-size="18" fill="#496879">患病风险、结合概率都适合这样表示</text>
  <text x="564" y="298" font-size="18" font-weight="600" fill="#2f6f73">pred = sigmoid(z)</text>
</svg>"""


def jax_grad_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="430" viewBox="0 0 920 430" role="img" aria-label="jax.grad 自动求导流程" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="430" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="362" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">jax.grad：你写 loss，JAX 自动返回梯度函数</text>
  <g font-size="18" font-weight="600" text-anchor="middle">
    <rect x="88" y="140" width="170" height="82" rx="14" fill="#eef5f5" stroke="#6aa3a0" stroke-width="3"/>
    <text x="173" y="174" fill="#31546b">loss_fn(params)</text>
    <text x="173" y="202" fill="#496879" font-size="16">输出必须是标量</text>
    <text x="286" y="190" font-size="22" fill="#31546b">→</text>
    <rect x="340" y="140" width="170" height="82" rx="14" fill="#fff5e8" stroke="#d59b55" stroke-width="3"/>
    <text x="425" y="174" fill="#8a5d21">jax.grad</text>
    <text x="425" y="202" fill="#8a5d21" font-size="16">自动链式法则</text>
    <text x="540" y="190" font-size="22" fill="#31546b">→</text>
    <rect x="594" y="140" width="220" height="82" rx="14" fill="#eef0fb" stroke="#7c8ed8" stroke-width="3"/>
    <text x="704" y="174" fill="#415f99">grads</text>
    <text x="704" y="202" fill="#415f99" font-size="16">形状和 params 对应</text>
  </g>
  <rect x="126" y="272" width="660" height="70" rx="14" fill="#f8fbfb" stroke="#d9e1e5" stroke-width="2"/>
  <text x="150" y="316" font-size="19" fill="#496879">例：params = {'weight': 0.8, 'bias': -0.1} → grads 也是 {'weight': ..., 'bias': ...}</text>
</svg>"""


def bayes_numeric_svg() -> str:
    return """
<svg class="svg-study" xmlns="http://www.w3.org/2000/svg" width="920" height="450" viewBox="0 0 920 450" role="img" aria-label="贝叶斯公式的数值例子" preserveAspectRatio="xMidYMid meet">
  <rect width="920" height="450" rx="22" fill="#fbfcfd"/>
  <rect x="36" y="34" width="848" height="382" rx="18" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="86" y="78" font-size="19" font-weight="600" fill="#22313a">贝叶斯：阳性之后，真实患病概率是多少？</text>
  <g font-size="19" font-weight="600" text-anchor="middle">
    <rect x="88" y="124" width="170" height="74" rx="14" fill="#eef0fb" stroke="#7c8ed8" stroke-width="3"/>
    <text x="173" y="154" fill="#415f99">Prior</text><text x="173" y="180" fill="#415f99">P(患)=0.01</text>
    <text x="278" y="168" font-size="22" fill="#31546b">×</text>
    <rect x="318" y="124" width="210" height="74" rx="14" fill="#fff5e8" stroke="#d59b55" stroke-width="3"/>
    <text x="423" y="154" fill="#8a5d21">Likelihood</text><text x="423" y="180" fill="#8a5d21">P(+|患)=0.9</text>
    <text x="548" y="168" font-size="22" fill="#31546b">÷</text>
    <rect x="590" y="124" width="230" height="74" rx="14" fill="#eef5f5" stroke="#6aa3a0" stroke-width="3"/>
    <text x="705" y="154" fill="#31546b">Evidence</text><text x="705" y="180" fill="#31546b">P(+)=0.0585</text>
  </g>
  <text x="460" y="252" text-anchor="middle" font-size="19" font-weight="600" fill="#2f6f73">Posterior = 0.9×0.01 / 0.0585 ≈ 15.4%</text>
  <rect x="122" y="300" width="676" height="72" rx="14" fill="#fff8ee" stroke="#d59b55" stroke-width="2"/>
  <text x="150" y="344" font-size="19" fill="#8a5d21">直觉：检测阳性很重要，但罕见病的先验很低，假阳性也会占很大比例。</text>
</svg>"""


def gaussian_svg() -> str:
    width, height = 1100, 650
    plot_left, plot_right = 112, 1000
    plot_top, plot_bottom = 112, 502
    x_min, x_max = -3.6, 3.6
    max_y = 1 / math.sqrt(2 * math.pi)

    def sx(x: float) -> float:
        return plot_left + (x - x_min) / (x_max - x_min) * (plot_right - plot_left)

    def sy(y: float) -> float:
        return plot_bottom - y / max_y * (plot_bottom - plot_top) * 0.86

    def pdf(x: float) -> float:
        return 1 / math.sqrt(2 * math.pi) * math.exp(-0.5 * x * x)

    xs = [x_min + i * (x_max - x_min) / 320 for i in range(321)]
    curve_points = " ".join(f"{sx(x):.1f},{sy(pdf(x)):.1f}" for x in xs)
    full_area = f"{sx(x_min):.1f},{plot_bottom} {curve_points} {sx(x_max):.1f},{plot_bottom}"

    def area_between(left: float, right: float) -> str:
        sub = [x for x in xs if left <= x <= right]
        return (
            f"{sx(left):.1f},{plot_bottom} "
            + " ".join(f"{sx(x):.1f},{sy(pdf(x)):.1f}" for x in sub)
            + f" {sx(right):.1f},{plot_bottom}"
        )

    markers = []
    for xpos, label, color in [
        (-2, "μ - 2σ", "#a97722"),
        (-1, "μ - σ", "#c48639"),
        (0, "μ", "#22313a"),
        (1, "μ + σ", "#c48639"),
        (2, "μ + 2σ", "#a97722"),
    ]:
        markers.append(
            f'<line x1="{sx(xpos):.1f}" y1="{plot_bottom}" x2="{sx(xpos):.1f}" y2="{sy(pdf(xpos)):.1f}" stroke="{color}" stroke-width="3" stroke-dasharray="8 8"/>'
        )
        markers.append(
            f'<text x="{sx(xpos):.1f}" y="{plot_bottom + 35}" text-anchor="middle" class="small" fill="{color}">{label}</text>'
        )

    x_new = 1.6
    return f"""
<svg class="gaussian-svg" xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="高斯分布和 z-score 图" preserveAspectRatio="xMidYMid meet">
  <style>
    .g-title {{ font: 700 30px Arial, sans-serif; fill: #22313a; }}
    .g-label {{ font: 700 22px Arial, sans-serif; fill: #22313a; }}
    .small {{ font: 700 17px Arial, sans-serif; }}
    .muted {{ font: 500 18px Arial, sans-serif; fill: #496879; }}
    .g-formula {{ font: 700 23px Arial, sans-serif; fill: #22313a; }}
  </style>
  <rect x="0" y="0" width="{width}" height="{height}" rx="26" fill="#fbfcfd"/>
  <rect x="38" y="38" width="{width - 76}" height="{height - 76}" rx="20" fill="#ffffff" stroke="#d9e1e5" stroke-width="2"/>
  <text x="{width / 2}" y="78" text-anchor="middle" class="g-title">高斯分布与 z-score</text>
  <text x="{width / 2}" y="112" text-anchor="middle" class="muted">μ 是中心；σ 是正常波动的尺度</text>

  <line x1="{plot_left}" y1="{plot_bottom}" x2="{plot_right}" y2="{plot_bottom}" stroke="#c8d4da" stroke-width="3"/>
  <line x1="{plot_left}" y1="{plot_bottom}" x2="{plot_left}" y2="{plot_top}" stroke="#c8d4da" stroke-width="3"/>
  <text x="{plot_right}" y="{plot_bottom + 68}" text-anchor="end" class="muted">测量值 x</text>
  <text x="62" y="{plot_top + 20}" text-anchor="middle" class="muted" transform="rotate(-90 62 {plot_top + 20})">概率密度</text>

  <polygon points="{full_area}" fill="#7fb8b2" opacity="0.18"/>
  <polygon points="{area_between(-1, 1)}" fill="#7fb8b2" opacity="0.45"/>
  <polygon points="{area_between(-2, -1)}" fill="#d5a24b" opacity="0.28"/>
  <polygon points="{area_between(1, 2)}" fill="#d5a24b" opacity="0.28"/>
  <polyline points="{curve_points}" fill="none" stroke="#2f6f73" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>

  {''.join(markers)}

  <defs>
    <marker id="gaussian-arrow" markerWidth="9" markerHeight="9" refX="7.5" refY="4.5" orient="auto">
      <path d="M1.5,1.5 L7.5,4.5 L1.5,7.5 Z" fill="#d65f5f"/>
    </marker>
  </defs>
  <circle cx="{sx(x_new):.1f}" cy="{sy(pdf(x_new)):.1f}" r="11" fill="#d65f5f" stroke="#ffffff" stroke-width="2.6"/>
  <path d="M 908 214 C 858 244, 804 322, {sx(x_new) + 12:.1f} {sy(pdf(x_new)) - 10:.1f}" fill="none" stroke="#d65f5f" stroke-width="3" marker-end="url(#gaussian-arrow)"/>
  <rect x="788" y="162" width="245" height="74" rx="14" fill="#fff7f7" stroke="#e1aaaa" stroke-width="2"/>
  <text x="810" y="195" class="small" fill="#914141">例：x = μ + 1.6σ</text>
  <text x="810" y="222" class="small" fill="#914141">所以 z-score = 1.6</text>

  <text x="{width / 2}" y="{height - 58}" text-anchor="middle" class="g-formula">z = (x - μ) / σ：离中心有几个 σ</text>
</svg>"""


def concept_diagram(kind: str) -> str:
    diagrams = {
        "overview": """
<div class="flow-wrap" role="img" aria-label="学习主线图">
  <div class="flow-node teal">表示</div><div class="flow-arrow">→</div>
  <div class="flow-node blue">计算</div><div class="flow-arrow">→</div>
  <div class="flow-node amber">学习</div><div class="flow-arrow">→</div>
  <div class="flow-node purple">概率</div><div class="flow-arrow">→</div>
  <div class="flow-node green">判断</div>
</div>""",
        "gradient": """
<div class="concept-plot gradient-plot" role="img" aria-label="梯度下降图">
  <div class="axis-x"></div>
  <div class="axis-y"></div>
  <div class="axis-label-x">参数 w</div>
  <div class="axis-label-y">Loss</div>
  <div class="curve-seg seg1"></div>
  <div class="curve-seg seg2"></div>
  <div class="curve-seg seg3"></div>
  <div class="curve-seg seg4"></div>
  <div class="current-dot"></div>
  <div class="next-dot"></div>
  <div class="grad-arrow">grad：loss 增大</div>
  <div class="neg-grad-arrow">-grad：loss 减小</div>
  <div class="valley-label">loss 更低</div>
  <div class="plot-label top">训练时沿 -grad 更新参数，让 loss 往低处走</div>
  <div class="plot-label bottom">w_new = w - eta * grad</div>
</div>""",
        "chain": """
<div class="flow-stack" role="img" aria-label="前向传播和反向传播流程图">
  <div class="flow-row">
    <div class="flow-title">前向传播</div>
    <div class="flow-chip blue">输入 x</div><div class="flow-arrow">→</div>
    <div class="flow-chip blue">z = w*x + b</div><div class="flow-arrow">→</div>
    <div class="flow-chip blue">pred</div><div class="flow-arrow">→</div>
    <div class="flow-chip red">Loss</div>
  </div>
  <div class="flow-row">
    <div class="flow-title">反向传播</div>
    <div class="flow-chip red">dLoss/dpred</div><div class="flow-arrow">→</div>
    <div class="flow-chip amber">dpred/dz</div><div class="flow-arrow">→</div>
    <div class="flow-chip green">dz/dw</div><div class="flow-arrow">→</div>
    <div class="flow-chip green">dLoss/dw</div>
  </div>
  <div class="flow-note">链式法则：dLoss/dw = dLoss/dpred × dpred/dz × dz/dw</div>
</div>""",
        "autograd": """
<div class="flow-stack" role="img" aria-label="JAX 自动求导流程图">
  <div class="flow-row">
    <div class="flow-chip blue">你写 loss_fn</div><div class="flow-arrow">→</div>
    <div class="flow-chip amber">JAX 追踪计算</div><div class="flow-arrow">→</div>
    <div class="flow-chip amber">形成计算图</div>
  </div>
  <div class="flow-row">
    <div class="flow-chip red">标量 Loss</div><div class="flow-arrow">→</div>
    <div class="flow-chip green">反向链式法则</div><div class="flow-arrow">→</div>
    <div class="flow-chip green">grads</div>
  </div>
  <div class="flow-note">jax.grad 负责求梯度；优化器再用梯度更新参数。</div>
</div>""",
        "normal": gaussian_svg(),
        "bayes": """
<div class="flow-wrap bayes-flow" role="img" aria-label="贝叶斯更新图">
  <div class="flow-node blue"><strong>Prior</strong><span>旧知识</span></div><div class="flow-arrow">+</div>
  <div class="flow-node amber"><strong>Likelihood</strong><span>新证据</span></div><div class="flow-arrow">→</div>
  <div class="flow-node green"><strong>Posterior</strong><span>新信念</span></div>
  <div class="flow-formula">posterior = likelihood × prior / evidence</div>
</div>""",
        "learn": """
<div class="flow-stack" role="img" aria-label="训练学习流程图">
  <div class="flow-row">
    <div class="flow-chip blue">前向传播</div><div class="flow-arrow">→</div>
    <div class="flow-chip red">计算 Loss</div><div class="flow-arrow">→</div>
    <div class="flow-chip amber">反向传播求 grads</div><div class="flow-arrow">→</div>
    <div class="flow-chip green">w_new = w - eta*grad</div>
  </div>
  <div class="flow-note">反向传播回答“梯度是多少”；梯度下降回答“参数怎么改”。</div>
</div>""",
        "vector": vector_svg(),
        "dot": dot_product_svg(),
        "matrix": matrix_svg(),
        "derivative": derivative_svg(),
        "mse-mle": mse_mle_svg(),
        "shape-axis": shape_axis_svg(),
        "gradient-vector": gradient_vector_svg(),
        "sigmoid": sigmoid_svg(),
        "jax-grad": jax_grad_svg(),
        "bayes-numeric": bayes_numeric_svg(),
    }
    return f'<div class="visual-panel diagram">{diagrams[kind]}</div>'


def diagram_for(title: str, body: str) -> str:
    t = title + "\n" + body[:800]
    if "总主线" in t or "学习导航" in t or "路线" in t:
        return concept_diagram("overview")
    if "链式法则" in t or "前向传播" in t or "反向传播" in t:
        return concept_diagram("chain")
    if "jax.grad" in t or "自动求导" in t:
        return concept_diagram("autograd")
    if "梯度下降" in t or "w_new" in t:
        return concept_diagram("gradient")
    if "高斯" in t or "z-score" in t or "sigma" in t:
        return concept_diagram("normal")
    if "贝叶斯" in t or "posterior" in t or "prior" in t:
        return concept_diagram("bayes")
    return ""



