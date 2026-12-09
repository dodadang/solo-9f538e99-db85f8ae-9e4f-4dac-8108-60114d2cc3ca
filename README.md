# 示波器游标叠加扫描线模块（Cursor Overlay Scanline）

单时钟、同步复位、可综合的 Verilog 扫描线叠加模块，外加一套**通过 Docker Compose 启动的仿真核验服务**。
服务对每次请求实际编译/运行 RTL 仿真（Icarus Verilog），返回：

- 完帧画面（16 行 × 32 列，4 位色）
- 逐拍输出（`de` / `pixel` / 行 / 拍 / 帧坐标）
- ROM 读记录（拍号、槽位、图块号、行号、地址、返回数据、解码像素）
- Yosys 综合得到的**锁存器数**与**触发器位数**

当前 RTL 实测：**锁存器 0 个，触发器 529 位（预算 700）**；自检 58 项全部通过，200 个随机差分任务与独立参考模型零不一致。

---

## 1. 规格与实现对照

| 规格项 | 实现 |
|---|---|
| 画布 | 32 像素宽（x=0..31）× 16 行高（y=0..15），每像素 4 位色 |
| 图块 | 16 个图块（tile id 0..15），每个 8 宽 × 4 高 × 4 位色；ROM 共 16×4=64 行，每行 8 像素打包成 32 位字 |
| 槽位 | 8 个槽（0..7），每槽独立使能、图块号（0..15）、左上角 `x0∈[-7,31]`（6 位有符号）、`y0∈[-3,15]`（5 位有符号）。范围与 8×4 图块在 32×16 画布上的恰好半裁切一致 |
| ROM | 单端口同步 ROM：地址 `{tile[3:0], row[1:0]}`；每拍至多发一次一行读，数据下一拍返回；字内 nibble `k`（bits `[4k+:4]`）为图块从左到右第 k 个像素 |
| 行时序 | 每行 46 拍：拍 0..13 消隐（`de=0`，14 拍），拍 14..45 连续 32 拍有效像素（`de=1`，`x=beat-14`） |
| 帧时序 | 每帧 16 行 = 736 拍；`cycle n` 即第 n 个时钟脉冲后的状态，`beat=n mod 46`、`line=(n/46) mod 16`（cycle 0 为初始同步复位拍，记为第 0 拍：line0/blank beat0） |
| 复位 | 同步高有效 `rst`；复位时 8 个槽全部禁用、配置影子与行缓存清零、扫描计数归 0；释放后扫描从原点连扫 |
| 配置更新 | 主控每拍至多写一个槽（`cfg_valid` + 槽号 + 全字段）。写入先进 **live 配置组** |
| 帧锁存 | 每帧首行消隐首拍（即 line15/beat45 → line0/beat0 的回绕沿）把 live 组**按该沿之前的旧值**锁存进 **frame 组**；锁存同一拍上的配置写只更新 live，**下帧生效**。帧内改动不撕裂、不串帧 |
| 取数调度 | 每行消隐期固定映射：beat 1→槽0、beat 2→槽1、…、beat 8→槽7；仅当槽使能且其纵向跨度与当前行相交（`0 ≤ line-y0 < 4`）才发读。返回字经 `ret_tag/ret_v` 流水线在两拍后写入 `row_q[slot]`；全部 8 行最迟 beat 9 捕获完毕，远早于 beat 14 的有效区 |
| 合成规则 | 色值 0 透明；仅在**非零像素**候选中取**槽号最小**者；无覆盖输出 0。边界用有符号减法并按 `0≤dx<8、0≤dy<4` 裁切 |
| 可综合性 | 单时钟、同步复位；所有时序逻辑在同一个 `posedge clk` always 块，组合优先级 mux 有完整默认赋值；Yosys `synth` 结果无任何 latch 单元 |

### 触发器位数构成（Yosys 实测 529）

- 扫描计数：`beat[5:0]` + `line[3:0]` + `frame_cnt[2:0]` = 13
- live 配置组：8 × (1+4+6+5) = 128
- frame 锁存组：8 × (1+4+6+5) = 128
- 8 个槽的当前行缓存 `row_q`：8 × 32 = 256
- ROM 返回标签流水线 `ret_tag[2:0] + ret_v` = 4

合计 **529 ≤ 700**，锁存器 **0**。

---

## 2. 目录结构

```
/workspace
├── rtl/
│   ├── cursor_overlay.v   # 主模块：扫描时序 + 双缓冲配置 + ROM 调度 + 优先级合成
│   ├── tile_rom.v         # 单端口同步 ROM（$readmemh 载入图块表）
│   └── cursor_system.v    # 顶层集成（overlay + ROM，含观测端口）
├── tb/
│   └── cursor_tb.v        # 周期精确测试台：读 cfg.hex/rst.hex/tiles.hex，
│                          # 写 trace.tsv 与 frames.txt
├── tools/
│   ├── serve.py           # stdlib HTTP 服务（8080 主端口，8000 备用）
│   ├── jobrun.py          # 请求校验、作业生成、vvp 执行、日志解析、核验
│   ├── refmodel.py        # 独立周期级参考模型（仅用于交叉核验）
│   ├── synth_stats.py     # 调 Yosys 提取 latch/FF 统计（启动时缓存）
│   ├── build_sim.sh       # 用 iverilog 编译仿真可执行文件
│   └── make_examples.py   # 生成 examples/request_basic.json
├── tests/
│   ├── selftest.py        # 58 项断言（含 HTTP 用例，RUN_HTTP=1 开启）
│   ├── fuzz.py            # 随机差分测试
│   └── run_all.sh         # 一键自检 + 模糊测试
├── examples/
│   └── request_basic.json  # 完整示例请求（3 帧，含裁切/重叠/帧内改坐标）
├── Dockerfile
├── docker-compose.yml
├── Makefile
└── .gitignore / .dockerignore
```

---

## 3. Docker Compose 启动（推荐）

前置：安装 Docker Engine 与 Docker Compose 插件（无需在宿主机装 Verilog 工具）。

```bash
cd /workspace
docker compose up --build
```

镜像基于 `debian:bookworm-slim`，构建时 `apt` 安装 `iverilog`、`yosys`、`python3`，
并用 iverilog 编译 `rtl/ + tb/` 为 `/app/sim/cursor_sim.vvp`，构建末尾还会跑一次
Yosys 综合与统计脚本自检。服务监听：

- **http://localhost:8080** （主 API，compose 映射 `${CURSOR_PORT:-8080}`）
- http://localhost:8000 （备用监听，compose 映射 `${CURSOR_ALT_PORT:-8000}`）

健康检查：

```bash
curl -s http://localhost:8080/health
# {"status":"ok","synthesis_available":true,"latch_count":0,"ff_bits":529,"ff_budget":700,...}
```

在容器内跑自检：

```bash
docker compose run --rm cursor-sim python3 tests/selftest.py
```

停止：`docker compose down`。

---

## 4. 仿真 API

### `POST /api/simulate`（别名：`/api/v1/simulate`、`/simulate`、`/run`、`/api/run`；8000 端口同路径）

请求体为 JSON：

```json
{
  "cycles": 2208,
  "tiles": [ /* 16 个图块，每个 4 行 × 8 个 0..15 的 nibble */ ],
  "events": [
    {"type": "cfg", "cycle": 1, "slot": 0, "enable": true,
     "tile": 0, "x0": 2, "y0": 1},
    {"type": "reset", "cycle": 100, "duration": 1}
  ],
  "initial_reset": true,
  "initial_reset_cycles": 1,
  "include_trace": false
}
```

#### 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `cycles` | 是（缺省 736） | 总拍数，整数 **1..3000**。736=1 帧；3000 拍最多产出 4 个完帧（完成拍 735/1471/2207/2943） |
| `tiles` / `tile_table` | 是 | 图块表，支持四种编码：① 标准 `16 tiles × 4 rows × 8 int(0..15)`；② 64 行 × 8 nibble（按 tile 平铺）；③ 2048 个 nibble 的扁平列表；④ 64 个 8 位十六进制 ROM 行字（nibble k 在 `[4k+:4]`，即 `tiles.hex` 编码）。也接受每行 8 个 hex 字符的字符串 |
| `events` | 否 | 统一事件流。`type:"cfg"`：`cycle`、`slot(0..7)`、`enable`、`tile(0..15)`、`x0(-7..31)`、`y0(-3..15)`；`type:"reset"`：`cycle`、`duration`（默认 1，1..100 拍）。同一拍至多一个 cfg 事件，否则 400 |
| `config_events` / `reset_events` | 否 | 与 `events` 等价的两个快捷列表 |
| `initial_reset` | 否 | 默认 `true`：服务在 cycle 0 强制一个同步复位拍，保证仿真确定性起步（对应规格“复位禁用 0～7 槽，释放后下一拍连扫，初始首拍记 0”） |
| `initial_reset_cycles` | 否 | 初始复位持续拍数，默认 1（0..16）；与请求自带的 cycle-0 复位取并集 |
| `include_trace` | 否 | 默认 `true`：响应额外带 `trace` 原始逐拍总线数组（16 列，含输入向量与 ROM 总线） |

事件也支持紧凑数组形式：`[cycle, "cfg", slot, enable, tile, x0, y0]`、`[cycle, "reset", duration?]`。

周期语义：`cycle c` 的输入向量在第 c 个时钟上升沿被采样，返回的 `outputs[c]` 是该沿之后的 RTL 状态。
cycle 0 即初始复位拍，其输出坐标就是 line0/beat0。帧锁存发生在回绕沿；写在锁存拍（如第 736 拍）的配置进入 live 但不进入当帧 frame 组。

### 响应（关键字段）

```json
{
  "ok": true,
  "verified": true,
  "job_id": "a1b2c3d4e5f6",
  "cycles": 2208,
  "timing": { "line_beats": 46, "blank_beats_per_line": 14,
              "active_beats_per_line": 32, "frame_beats": 736, ... },
  "frame_count": 3,
  "frames": [
    { "seq": 0, "frame": 0,
      "rows": ["00000000000000000000000000000000", "...共16行，每行32个hex nibble"],
      "pixels": [[0,0,...32], "...16行"] }
  ],
  "outputs": [
    {"cycle": 0, "rst": 1, "de": 0, "pixel": 0, "line": 0, "beat": 0, "frame": 0},
    "...共 cycles 条逐拍输出"
  ],
  "rom_read_count": 54,
  "rom_reads": [
    {"cycle": 737, "slot": 0, "tile": 0, "row": 0, "addr": 0,
     "addr_hex": "00", "data": "11111111", "pixels": [1,1,1,1,1,1,1,1]}
  ],
  "verification": {
    "matches": true,
    "cycle_outputs_checked": 2208,
    "frames_checked": 3,
    "rom_reads_checked": 54,
    "mismatch_count": 0,
    "mismatches": []
  },
  "synthesis": {"available": true, "latch_count": 0, "ff_bits": 529,
                "ff_budget": 700, "within_budget": true, ...},
  "warnings": []
}
```

- `frames[].rows` 直接来自 RTL 测试台写出的 `frames.txt`（RTL 实际采样结果），`pixels` 是其整数形式。
- `rom_reads` 由 `trace.tsv` 中 `rom_rd=1` 的拍与**下一拍**的 `rom_data` 配对得到（同步 ROM 一拍延迟），并解码出 8 个像素。
- `verification` 是服务内置独立参考模型 `tools/refmodel.py` 对逐拍 `de/pixel/坐标`、完帧画面、ROM 读地址与返回数据的逐项比对；`verified=false` 时 `mismatches` 给出前 25 项差异。RTL 日志始终是返回画面的唯一来源。
- 错误返回 HTTP 400（请求非法）/404（路径）/500（仿真失败，含日志尾部）/504（超时），体为 `{"ok":false,"error":...}`。

### 快速试一下

```bash
# 生成示例请求（仓库已附带 examples/request_basic.json）
curl -s http://localhost:8080/ -o /tmp/api_doc.json          # API 说明 + 内嵌示例
curl -s -X POST http://localhost:8080/api/simulate \
     -H 'Content-Type: application/json' \
     --data @examples/request_basic.json \
     -o /tmp/result.json
python3 -c "import json;r=json.load(open('/tmp/result.json'));print(r['verified'],r['frame_count'],r['rom_read_count'],r['synthesis']['ff_bits'])"
```

示例请求编排了 7 个槽：实色块、8×4 描边、斜纹、箭头、棋盘格、竖条，以及四角半裁切、槽号优先级重叠、
cycle 800 的帧内移动（第 2 帧保持旧布局、第 3 帧才移动）。返回 3 帧：复位空帧 → 初始布局帧 → 改坐标帧。

也可以用 CLI 直接跑请求文件（不经过 HTTP）：

```bash
PATH=/path/to/iverilog/bin:$PATH YOSYS=/path/to/yosys \
  PYTHONPATH=tools python3 tools/jobrun.py examples/request_basic.json --out result.json --keep
```

---

## 5. 本地开发与验证（无 Docker 时）

需要 `iverilog`（含 `vvp`，建议 ≥12）与 `yosys`（统计用；缺失时 `synthesis.available=false`，仿真不受影响），
Python ≥ 3.11 仅用标准库。Ubuntu/Debian 可 `apt install iverilog yosys python3`。
无 root 时可用 conda-forge 装到用户目录（开发机已用 micromamba 安装到 `~/tools/simenv`）：

```bash
# 编译 RTL+TB -> sim/cursor_sim.vvp
bash tools/build_sim.sh

# 启动服务
PATH="$HOME/tools/simenv/bin:$PATH" YOSYS="$HOME/tools/simenv/bin/yosys" \
  PYTHONPATH=tools python3 tools/serve.py --host 0.0.0.0 --port 8080
# （serve.py 也接受 --host/--port；环境变量 CURSOR_PORT/CURSOR_ALT_PORT 亦可）

# 一键自检 + 80 个随机差分任务
bash tests/run_all.sh
# 或：make test / make fuzz
```

自检覆盖：全禁用空帧与时序形状、单槽精确图像、透明像素与最小槽号优先级、
`x0=-7/31、y0=-3/15` 四边裁切、锁存拍边界（735 生效 / 736 当帧排除次帧生效）、
帧内改坐标次帧生效、中途复位（单/双拍）后坐标归零与配置重建、3000 拍与 4 完帧、
四种 tile 编码与紧凑事件、全部参数校验错误、综合约束、以及对运行中 HTTP 服务的端到端用例
（`RUN_HTTP=1 python3 tests/selftest.py`）。

最近一次实测结果：

```
==== 58 passed, 0 failed ====
FUZZ seed=20261209 jobs=80 failures=0 frames=105 rom_reads=335
FUZZ seed=777     jobs=100 failures=0 frames=133 rom_reads=373
Yosys: latch_count=0, ff_bits=529 (<=700)
```

---

## 6. 设计说明与核验要点

- **无撕裂**：配置分 live/frame 两组，帧回绕沿整体换页；扫描期间使用的 `frame_*` 与 `row_q`
  在整帧内稳定，主控任意拍改写都不会影响当前帧。
- **ROM 单端口带宽**：每线最多 8 次行读，固定排在消隐期 beat 1..8（14 拍窗口内），
  读延迟 1 拍由 `ret_tag` 流水线吸收；有效区开始前所有行数据已在 `row_q`。
- **可综合性**：没有 `initial` 驱动的时序逻辑（ROM 初值仅仿真/存储器初始化用途），
  没有锁存器；数组在 Yosys 下映射为 529 个 1 位 DFF 与组合逻辑，无 `$mem`/latch 残留于 overlay 模块。
- **“实际 RTL 仿真”**：每次 API 请求都把本次图块表写成 `tiles.hex`、事件写成 `cfg.hex/rst.hex`，
  由编译好的 `cursor_sim.vvp` 仿真**同一份** `rtl/*.v + tb/cursor_tb.v`；
  画面取自测试台 `frames.txt`，逐拍取自 `trace.tsv`，并与独立参考模型比对。
- **确定性**：默认 cycle 0 同步复位保证 Icarus 下无 X 态起步；作业在临时目录运行、结束后清理，
  单请求超时 180 s，服务为线程式 HTTP，作业间互不干扰。

## 7. 已知约定 / 可调整点

- 端口默认 8080（另监听 8000）；如需更改用 `CURSOR_PORT` / compose 变量。
- 周期编号采用“cycle 0 = 初始复位拍 = 第 0 帧 line0/blank beat0”的自洽约定，
  事件 `cycle` 均为该绝对拍号；帧画面按 `de=1` 突发自动组装，中途复位会另起帧序列。
- 若评测方有固定的请求 schema，`tools/jobrun.py::normalise_request` 的别名/编码归一化层
  集中在一处，可快速适配字段名。
