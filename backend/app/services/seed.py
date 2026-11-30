"""种子数据：3 个预置测试账号 + 全学期高拟真原创合规高校课程资料、DDL、复习计划与历史对话。

知识库来源优先级：
1) <项目根>/学习资料/ 或 materials_catalog.json（若部署环境提供）；
2) 默认使用内置全学期原创多格式教学资料库（覆盖 6 门计算机核心课与 5 门硬件基础课，
   动态生成内嵌 CJK 字体的多页 PDF 课件、带对比/评分表的 Word 讲义与实验指导、
   多页结构化 PPTX 课件以及排版丰富的 Markdown 笔记与期末模拟试题），全部原创合规、无版权搬运与真实隐私。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..models import (ChatMessage, ChatSession, Chunk, Course, DDL, DocumentFile, Exam,
                      Notification, ReviewTask, User)
from ..security import hash_password
from .ingest import FOLDER_COURSE_MAP, get_or_create_course, ingest_file
from .parser import SUPPORTED_EXT
from .review import (fallback_tree, flatten_points, reschedule_after_progress,
                     schedule_plan, stub_tree, sync_exam_ddl)
from .vector_store import vector_store

logger = logging.getLogger("zhinan.seed")

TEST_ACCOUNTS = [
    {"username": "demo1", "password": "echo123456", "nickname": "小南",
     "email": "", "seed_scope": "demo1"},
    {"username": "demo2", "password": "echo123456", "nickname": "小Echo",
     "email": "", "seed_scope": "demo2"},
    {"username": "demo3", "password": "echo123456", "nickname": "新生小白",
     "email": "", "seed_scope": ""},
]
DEMO_USERNAMES = frozenset(acc["username"] for acc in TEST_ACCOUNTS)

# ───────────────────────── demo1：全学期 6 门课原创教学 Markdown 资料 ─────────────────────────
# 注：demo1 同时会生成 3 份多页 PDF、2 份 Word 讲义/实验指导、2 份多页 PPTX，与下方 7 份 Markdown 共同组成 14 份全学期资料。
DOC_MAIN: dict[str, str] = {
    "数据结构-第5章-树与二叉树（课件）.md": """# 第5章 树与二叉树

## 5.1 树的基本概念
树是 n(n≥0) 个结点的有限集合。结点的度是其所拥有的子树数；树的度是树内各结点度的最大值。森林是 m 棵互不相交的树的集合。

## 5.2 二叉树的性质
性质1：在二叉树的第 i 层上至多有 2^(i-1) 个结点。性质2：深度为 k 的二叉树至多有 2^k - 1 个结点。性质3：对任何二叉树 T，若终端结点数为 n0，度为 2 的结点数为 n2，则 n0 = n2 + 1。具有 n 个结点的完全二叉树的深度为 ⌊log2 n⌋ + 1。

## 5.3 二叉树的遍历
先序遍历（NLR）、中序遍历（LNR）、后序遍历（LRN）与层序遍历（借助队列）。已知中序+先序或中序+后序可唯一确定一棵二叉树；仅知先序+后序不能唯一确定。

## 5.4 哈夫曼树及其应用
哈夫曼树又称最优二叉树，是带权路径长度 WPL 最小的二叉树。每次选取权值最小的两棵树合并，构造的哈夫曼编码是前缀编码。

## 5.5 树与森林的转换
利用孩子兄弟表示法实现树、森林与二叉树的相互转换：左指针指向第一个孩子，右指针指向右兄弟。
""",
    "数据结构-第6章-图论与最短路径（笔记）.md": """# 第6章 图论与最短路径复习笔记

> 本笔记整理自数据结构第 6 章课堂讲授与习题课重点，涵盖图的存储、遍历、最短路径、最小生成树与拓扑排序。

## 6.1 图的存储结构对比

| 存储方式 | 空间复杂度 | 判断 `(u, v)` 是否相邻 | 遍历顶点 `u` 的全部邻接点 | 适用场景 |
| --- | --- | --- | --- | --- |
| 邻接矩阵 | `O(V²)` | `O(1)` | `O(V)` | 稠密图、需要频繁查边权 |
| 邻接表 | `O(V + E)` | `O(deg(u))` | `O(deg(u))` | 稀疏图、DFS/BFS/Dijkstra |
| 十字链表 | `O(V + E)` | `O(deg+(u))` | `O(deg+(u))` | 有向图同时查入边与出边 |

## 6.2 图的遍历（DFS 与 BFS）

- **深度优先搜索（DFS）**：类似树的先序遍历，借助递归栈或显式栈，邻接表复杂度 `O(V + E)`，邻接矩阵 `O(V²)`。可用于连通分量统计、判环、拓扑排序。
- **广度优先搜索（BFS）**：按距源点层数扩展，借助队列实现，复杂度同 DFS。**无权图单源最短路**必用 BFS。

```python
from collections import deque

def bfs_shortest_path(adj: list[list[int]], src: int) -> list[int]:
    dist = [-1] * len(adj)
    dist[src] = 0
    q = deque([src])
    while q:
        u = q.popleft()
        for v in adj[u]:
            if dist[v] == -1:
                dist[v] = dist[u] + 1
                q.append(v)
    return dist
```

## 6.3 最短路径算法总结

| 算法 | 问题类型 | 是否允许负权边 | 时间复杂度 | 核心思想 |
| --- | --- | --- | --- | --- |
| BFS | 无权单源最短路 | 边权均为 1 | `O(V + E)` | 层次队列 |
| Dijkstra | 非负权单源最短路 | 否 | `O(V²)` / 堆优化 `O((V+E)log V)` | 贪心松弛最近未定顶点 |
| Bellman-Ford / SPFA | 含负权单源最短路 | 是（可检负环） | `O(VE)` | 最多 `V-1` 轮全边松弛 |
| Floyd-Warshall | 多源最短路 | 是（无负环） | `O(V³)` | 动态规划枚举中转点 `k` |

### 易错点提醒
1. **Dijkstra 不能处理负权边**：因为已经弹出确定最短距离的顶点不会再被松弛。
2. **Floyd 枚举顺序必须是 `k` 在最外层**：`dist[i][j] = min(dist[i][j], dist[i][k] + dist[k][j])`。

## 6.4 最小生成树（MST）与拓扑排序

- **Prim 算法**：从单点出发逐步扩充生成树，每次选距离树集合最近的边，朴素 `O(V²)` 适合稠密图。
- **Kruskal 算法**：按边权升序排序，借助并查集跳过成环边，`O(E log E)` 适合稀疏图。
- **拓扑排序（AOV 网）**：不断输出入度为 0 的顶点并删除其出边；若输出顶点数小于 `V`，说明存在有向环。拓扑序列一般不唯一。
- **关键路径（AOE 网）**：源点到汇点的**最长路径**；关键活动满足最早开始时间 `e(i) == l(i)`（时间余量为 0）。缩短工期必须压缩所有关键路径上的公共活动。

## 6.5 第6章作业自查清单
- [x] 手推邻接表与逆邻接表存储表示
- [x] 习题 6.2：写出从 `v0` 出发的 DFS 与 BFS 序列
- [ ] 习题 6.5：手算 Dijkstra 每一步 `dist[]` 与 `path[]` 更新表
- [ ] 核对 AOE 网各事件 `ve/vl` 与活动 `e/l` 计算过程
""",
    "数据结构-2024-2025学年期末模拟试题与解析.md": """# 数据结构期末模拟试题与参考解析（2024-2025 学年）

> 考试时长：120 分钟 ｜ 满分：100 分 ｜ 考查范围：线性表、栈队列、树与二叉树、图、查找、内部排序。

## 一、单项选择题（每题 2 分，共 10 分）

1. 设一棵完全二叉树共有 700 个结点，则该二叉树中叶子结点的个数为（ **B** ）。
   - A. 349　　B. 350　　C. 351　　D. 352
   - **解析**：完全二叉树中 `n1` 只能为 0 或 1。因 `n = n0 + n1 + n2 = 2*n0 - 1 + n1 = 700` 为偶数，故 `n1 = 1`，解得 `n0 = 350`。

2. 下列内部排序算法中，属于**不稳定排序**的是（ **C** ）。
   - A. 冒泡排序　　B. 直接插入排序　　C. 快速排序　　D. 归并排序

3. 对 `n` 个元素进行快速排序，平均时间复杂度为 `O(n log n)`，最坏情况为 `O(n²)`；最坏情况出现在**初始序列已经基本有序或逆序且每次选端点作枢轴**时。

4. 已知一棵二叉树的先序序列为 `ABDECF`，中序序列为 `DBEAFC`，则其后序序列为（ **DEBFCA** ）。

5. 对长度为 `n` 的有序顺序表进行折半查找（二分查找），查找成功时的平均查找长度约为 `log₂(n + 1) - 1`。

## 二、常见排序算法性能速查表

| 排序算法 | 平均时间 | 最坏时间 | 辅助空间 | 稳定性 |
| --- | --- | --- | --- | --- |
| 直接插入排序 | `O(n²)` | `O(n²)` | `O(1)` | 稳定 |
| 希尔排序 | `O(n^1.3)` | `O(n²)` | `O(1)` | 不稳定 |
| 快速排序 | `O(n log n)` | `O(n²)` | `O(log n)` | 不稳定 |
| 堆排序 | `O(n log n)` | `O(n log n)` | `O(1)` | 不稳定 |
| 二路归并排序 | `O(n log n)` | `O(n log n)` | `O(n)` | 稳定 |

## 三、应用手推题

### 1. 快速排序第一趟划分
对关键字序列 `{49, 38, 65, 97, 76, 13, 27}` 以首元素 `49` 为枢轴做一趟挖坑划分：
- 结果：`{27, 38, 13, 49, 76, 97, 65}`（枢轴 `49` 落位到下标 3）。

### 2. 哈夫曼树构造与 WPL 计算
给定叶结点权值集合 `{5, 7, 12, 18, 25}`：
1. 合并 `5 + 7 = 12`；
2. 合并 `12 + 12 = 24`；
3. 合并 `18 + 24 = 42`；
4. 合并 `25 + 42 = 67`。
- 带权路径长度 `WPL = 5×4 + 7×4 + 12×3 + 18×2 + 25×1 = 20 + 28 + 36 + 36 + 25 = 145`。

## 四、算法设计题

**题目**：设计算法判断一棵以二叉链表存储的二叉树是否为平衡二叉树（AVL），要求时间复杂度 `O(n)`。

```python
def is_balanced(root) -> bool:
    def height(node) -> int:
        if node is None:
            return 0
        lh = height(node.left)
        if lh == -1:
            return -1
        rh = height(node.right)
        if rh == -1 or abs(lh - rh) > 1:
            return -1
        return max(lh, rh) + 1

    return height(root) != -1
```
""",
    "操作系统-第3章-进程管理（课件）.md": """# 第3章 进程管理
（完整排版见《操作系统-第3章-进程管理（讲义）.docx》）
""",
    "操作系统-第4章-内存管理与虚拟内存（笔记）.md": """# 第4章 内存管理与虚拟内存复习笔记

## 4.1 连续内存分配与碎片

- **内部碎片**：已分配给进程的分区内部未被使用的空间（固定分区、分页的最后一页）。
- **外部碎片**：分区之间太小而无法分配给新进程的空闲区间（动态分区分配），可通过**紧凑（Compaction）**技术合并。

### 动态分区分配策略对比
| 算法 | 查找规则 | 特点与优缺点 |
| --- | --- | --- |
| 首次适应 First Fit | 从低地址找第一个足够大的空闲区 | 保留高址大空闲区，综合性能通常最好 |
| 邻近适应 Next Fit | 从上次查找结束位置继续循环找 | 避免低址聚集小碎片，但容易拆碎高址大空闲区 |
| 最佳适应 Best Fit | 找容量最小且能满足的空闲区 | 容易产生大量难以利用的微小外部碎片 |
| 最坏适应 Worst Fit | 找容量最大的空闲区切分 | 减少小碎片，但大作业到来时缺乏大空闲区 |

## 4.2 分页、快表 TLB 与分段存储

1. **基本分页存储**：
   - 逻辑地址 = `(页号 P, 页内偏移 W)`；物理地址 = `物理块号 × 页大小 + W`。
   - **快表（TLB）**：基于相联存储器实现的高速页表缓存。若 TLB 命中率为 `α`、访问快表耗时 `t`、访问主存耗时 `M`，则有效访问时间：
     `EAT = α × (t + M) + (1 - α) × (t + 2M)`。
   - **多级页表**：解决 32/64 位地址空间下单级页表占用大块连续内存的问题。
2. **分段 vs 分页**：
   - 分页对用户透明、一维地址空间、无外部碎片但有页内碎片；
   - 分段按程序逻辑模块划分、二维地址空间 `(段号, 段内偏移)`，便于代码共享与权限保护；
   - **段页式**：先按逻辑分段，每段内部再分页，兼顾共享保护与内存利用率。

## 4.3 请求分页与页面置换算法

虚拟内存建立在**时间局部性**和**空间局部性**之上，通过缺页中断按需调页。

| 置换算法 | 淘汰策略 | 特点与考点 |
| --- | --- | --- |
| 最佳置换 OPT | 淘汰未来最长时间不再访问的页 | 理论缺页率最低，仅作评估基准不可实时实现 |
| 先进先出 FIFO | 淘汰最早装入内存的页 | 实现最简单，可能出现 **Belady 异常**（页框增多缺页反增） |
| 最近最久未使用 LRU | 淘汰最近最长时间未访问的页 | 性能接近 OPT，无 Belady 异常，需硬件栈或计数器支持 |
| 时钟算法 Clock (NRU) | 循环扫描访问位 `R`，遇 1 置 0、遇 0 淘汰 | LRU 的低开销近似，改进型同时考虑修改位 `M` 减少写回磁盘 |

## 4.4 抖动（Thrashing）与工作集模型

- **抖动原因**：分配给进程的物理页框数少于其当前**工作集（Working Set）**大小，导致进程刚换出的页面立刻又发生缺页，系统大部分时间耗在磁盘换页、CPU 利用率骤降。
- **缓解措施**：
  - 采用局部置换策略避免单个进程抢占全局页框；
  - 依据工作集模型动态分配页框，控制并发多道程序度（挂起部分进程释放内存）。
""",
    "算法设计与分析-贪心与分治高频题解（笔记）.md": """# 算法设计与分析：分治法与贪心算法高频题解

## 1. 主定理（Master Theorem）速查

对于分治递归式 `T(n) = a T(n / b) + f(n)`（`a >= 1, b > 1`），记临界函数 `n^(log_b a)`：

| 情形 | 条件 | 渐近解 `T(n)` | 经典例子 |
| --- | --- | --- | --- |
| Case 1 | `f(n) = O(n^(log_b a - ε))` | `Θ(n^(log_b a))` | 二叉树遍历、Strassen 矩阵乘法 |
| Case 2 | `f(n) = Θ(n^(log_b a) · log^k n)` | `Θ(n^(log_b a) · log^(k+1) n)` | 归并排序 `T(n)=2T(n/2)+O(n)` → `Θ(n log n)` |
| Case 3 | `f(n) = Ω(n^(log_b a + ε))` 且满足正则条件 | `Θ(f(n))` | 线性时间中位数划分 |

## 2. 分治经典：归并排序统计逆序对

```python
def count_inversions(nums: list[int]) -> int:
    def sort_count(arr: list[int]) -> tuple[list[int], int]:
        if len(arr) <= 1:
            return arr, 0
        mid = len(arr) // 2
        left, c1 = sort_count(arr[:mid])
        right, c2 = sort_count(arr[mid:])
        merged, inv = [], c1 + c2
        i = j = 0
        while i < len(left) and j < len(right):
            if left[i] <= right[j]:
                merged.append(left[i]); i += 1
            else:
                merged.append(right[j]); j += 1
                inv += len(left) - i
        merged.extend(left[i:]); merged.extend(right[j:])
        return merged, inv

    return sort_count(nums)[1]
```

## 3. 贪心选择性质与区间调度证明

- **活动选择问题**：给定 `n` 个区间 `[s_i, f_i]`，求最多互不重叠活动数。
  - **贪心策略**：按结束时间 `f_i` 升序排序，每次选最早结束且与上一活动不冲突的区间。
  - **交换论证（Exchange Argument）**：若最优解首个活动 `a_k` 结束晚于贪心选出的 `a_1`，把 `a_k` 替换为 `a_1` 不减少数量且为后续留下更多时间，故存在包含 `a_1` 的最优解。
- **常见反例警示**：0-1 背包按单位价值贪心**不正确**（必须用 DP）；分数背包按单位价值贪心**正确**。
""",
    "计算机网络-Wireshark抓包实验指导（笔记）.md": """# 计算机网络：Wireshark 抓包实验预习与常用过滤笔记

## 1. 实验目标
1. 捕获并解析一次完整的 HTTP/HTTPS 访问背后的 **DNS 解析 → TCP 三次握手 → 数据传输 → TCP 四次挥手** 报文流程。
2. 观察 TCP 序列号 `Seq`、确认号 `Ack`、接收窗口 `Win` 与 MSS 选项的变化规律。

## 2. Wireshark 显示过滤表达式速查

| 筛选目的 | 过滤表达式 | 说明 |
| --- | --- | --- |
| 仅看 TCP 握手与挥手 | `tcp.flags.syn == 1 or tcp.flags.fin == 1` | 快速定位连接建立与关闭 |
| 过滤指定端口流量 | `tcp.port == 80 or tcp.port == 443` | 查看 Web 会话 |
| 跟踪单条 TCP 流 | `tcp.stream eq 0` | 右键报文 → Follow → TCP Stream |
| 排查丢包与重传 | `tcp.analysis.retransmission or tcp.analysis.fast_retransmission` | 观察超时重传与快重传 |
| 仅查看 DNS 查询 | `dns and udp.port == 53` | 核对域名解析耗时 |

## 3. 预习报告必答要点
- **为何抓包看到的 Seq 常从 0/1 开始？** Wireshark 默认开启 `Relative sequence numbers`（相对序号），真实初始序号 ISN 在字节面板中可见。
- **三次握手第 3 次 ACK 能否携带应用层数据？** 可以；第 1、2 次 SYN 报文不携带应用层数据但各消耗 1 个序号。
- **为什么主动关闭方需等待 `2MSL`（TIME_WAIT）？** 保证最后一个 ACK 可重传，并使本次连接残留的迟到报文在网络中全部消逝。
""",
    "离散数学-命题逻辑与等价演算（笔记）.md": """# 离散数学：命题逻辑与主范式速查笔记

## 1. 常用基本等值式

| 规律名称 | 等值公式 |
| --- | --- |
| 德摩根律 | `¬(P ∧ Q) ⇔ ¬P ∨ ¬Q` ；`¬(P ∨ Q) ⇔ ¬P ∧ ¬Q` |
| 蕴涵等值式 | `P → Q ⇔ ¬P ∨ Q` |
| 假言易位（逆否） | `P → Q ⇔ ¬Q → ¬P` |
| 归谬论 | `(P → Q) ∧ (P → ¬Q) ⇔ ¬P` |
| 分配律 | `P ∧ (Q ∨ R) ⇔ (P ∧ Q) ∨ (P ∧ R)` |
| 吸收律 | `P ∨ (P ∧ Q) ⇔ P` ；`P ∧ (P ∨ Q) ⇔ P` |

## 2. 主析取范式与主合取范式

- **极小项 `m_i`**：含全部 `n` 个命题变元或其否定的合取式，在且仅在成真赋值 `i` 下为真。
- **主析取范式（PDNF）**：由所有使公式成真的极小项析取而成，记为 `∑ m(...)`；可唯一判定两公式是否逻辑等价。
- **主合取范式（PCNF）**：由所有使公式成假的极大项合取而成，记为 `∏ M(...)`；极小项下标与极大项下标互补。

## 3. 自然推理常用规则
- **假言推理（MP）**：`P, P → Q ⇒ Q`
- **拒取式（MT）**：`¬Q, P → Q ⇒ ¬P`
- **假言三段论（HS）**：`P → Q, Q → R ⇒ P → R`
- **析取三段论（DS）**：`P ∨ Q, ¬P ⇒ Q`
- **CP 规则（附加前提证明法）**：要证 `Γ ⇒ P → Q`，等价于证明 `Γ ∪ {P} ⇒ Q`。
""",
    "大学物理（下）-波动光学公式速查（笔记）.md": """# 大学物理（下）：波动光学核心公式速查笔记

## 1. 光的干涉

### 杨氏双缝干涉
- 光程差：`δ = d · sinθ ≈ d · x / D`
- 明纹位置：`x_k = ± k · (D / d) · λ`（`k = 0, 1, 2, ...`）
- 暗纹位置：`x_k = ± (2k + 1) · (D / 2d) · λ`
- 相邻明（暗）条纹间距：`Δx = (D / d) · λ`

### 薄膜干涉与半波损失判定
| 折射率关系 | 反射面是否产生半波损失 `λ/2` | 垂直入射附加光程差 |
| --- | --- | --- |
| `n1 < n2 < n3` 或 `n1 > n2 > n3` | 两次反射同有或同无（抵消） | `δ = 2 n2 e` |
| `n1 < n2 > n3` 或 `n1 > n2 < n3` | 仅一侧有半波损失 | `δ = 2 n2 e + λ / 2` |

- **劈尖干涉**：相邻条纹对应厚度差 `Δe = λ / (2n)`，间距 `l = λ / (2nθ)`。
- **牛顿环**：明暗环半径 `r_k = sqrt(k R λ)`（暗环，中心接触点因半波损失呈暗斑）。

## 2. 光的衍射与光栅

- **单缝夫琅禾费衍射**：
  - 暗纹条件：`a sinθ = ± kλ`（`k = 1, 2, 3, ...`）
  - 中央明纹半角宽度：`sinθ_1 = λ / a`，线宽度 `Δx_0 = 2 f λ / a`（为其余明纹宽度的 2 倍）。
- **光栅方程**：`(a + b) sinθ = kλ`（`k = 0, ±1, ±2, ...`）；当满足 `(a + b) / a = k / k'` 时出现**缺级**现象。
""",
}

# ───────────────────────── demo2：硬件与基础 5 门课原创教学资料 ─────────────────────────
DOC_COCO: dict[str, str] = {
    "计算机组成原理-第4章-存储系统（课件）.md": """# 第4章 存储系统
（完整分页讲义见《计算机组成原理-第4章-存储系统（课件）.pdf》）
""",
    "计算机组成原理-指令系统与流水线（笔记）.md": """# 指令系统与五段流水线复习笔记

## 1. 指令格式与寻址方式

| 寻址方式 | 有效地址 `EA` | 访存次数（不含取指） | 典型用途 |
| --- | --- | --- | --- |
| 立即寻址 | 操作数就在地址码中 | 0 | 常量赋值 |
| 寄存器寻址 | `R` 中存放操作数 | 0 | 局部变量高频运算 |
| 直接寻址 | `EA = A` | 1 | 全局静态变量 |
| 间接寻址 | `EA = (A)` | 2 | 指针访问 |
| 相对寻址 | `EA = (PC) + A` | 1 | 分支跳转、程序浮动 |
| 变址寻址 | `EA = (IX) + A` | 1 | 数组循环遍历 |

## 2. CISC 与 RISC 核心区别
- **CISC（如 x86）**：指令数多、变长指令、允许运算指令直接访存、多用微程序控制器。
- **RISC（如 ARM / MIPS / RISC-V）**：精简定长指令、仅 Load/Store 访存、面向通用寄存器、流水线友好、多用硬布线控制器。

## 3. 五段指令流水线与冒险处理
五级流水：`取指 IF → 译码 ID → 执行 EX → 访存 MEM → 写回 WB`。

- **结构冒险（资源冲突）**：采用哈佛结构分离指令 Cache 与数据 Cache。
- **数据冒险（RAW 相关）**：采用**数据旁路/转发（Forwarding）**；Load-Use 冒险需插入 1 个气泡（Stall）或编译器指令重排。
- **控制冒险（分支转移）**：采用动态分支预测（2 位饱和计数器）与分支目标缓冲 BTB。
""",
    "电路分析-戴维南与诺顿等效电路（笔记）.md": """# 电路分析：戴维南定理与诺顿定理复习笔记

## 1. 定理核心表述
任意线性含源一端口网络 `N`，对其外部电路而言，总可以等效为：
- **戴维南等效电路**：一个理想电压源 `U_oc` 与一个等效电阻 `R_eq` 的串联组合；
- **诺顿等效电路**：一个理想电流源 `I_sc` 与一个等效电阻 `R_eq` 的并联组合，满足 `U_oc = I_sc · R_eq`。

## 2. 求解三步法
1. **求开路电压 `U_oc`**：断开外接负载，利用节点电压法或网孔电流法求端口电压。
2. **求等效电阻 `R_eq`**：
   - 无受控源时：令内部独立电压源短路、独立电流源开路，直接串并联求阻值；
   - **含受控源时**：必须使用**外加电源法（加压求流 `U/I`）**或**开路电压/短路电流法（`U_oc / I_sc`）**，切勿直接将受控源置零。
3. **最大功率传输条件**：负载电阻 `R_L = R_eq` 时负载获得最大功率 `P_max = U_oc² / (4 R_eq)`。
""",
    "C++程序设计-类与对象及RAII规范（笔记）.md": """# C++ 程序设计：类、对象与 RAII 资源管理笔记

## 1. 构造、析构与拷贝控制（Rule of Five）
- **构造函数初始化列表**：对于 `const` 成员、引用成员和无默认构造函数的类成员，必须在初始化列表中初始化；初始化顺序按**类内声明顺序**执行，而非初始化列表书写顺序。
- **浅拷贝陷阱**：类内含裸指针管理堆内存时，默认拷贝构造仅复制指针地址会导致析构时重复 `delete`（Double Free）。

```cpp
#include <algorithm>
#include <cstddef>

class IntBuffer {
public:
    explicit IntBuffer(std::size_t n) : size_(n), data_(n ? new int[n]() : nullptr) {}
    ~IntBuffer() { delete[] data_; }

    // 拷贝构造（深拷贝）
    IntBuffer(const IntBuffer& rhs) : size_(rhs.size_), data_(rhs.size_ ? new int[rhs.size_] : nullptr) {
        std::copy(rhs.data_, rhs.data_ + size_, data_);
    }

    // 移动构造（转移所有权）
    IntBuffer(IntBuffer&& rhs) noexcept : size_(rhs.size_), data_(rhs.data_) {
        rhs.size_ = 0;
        rhs.data_ = nullptr;
    }

private:
    std::size_t size_;
    int* data_;
};
```

## 2. 现代 C++ 实验提交规范
- 优先使用 `std::unique_ptr` / `std::vector` 替代裸 `new` / `delete`；
- 成员函数不修改对象状态时务必加 `const` 修饰；
- 实验四请附编译命令（`g++ -std=c++17 -Wall -Wextra`）与运行截图。
""",
    "数字逻辑-组合逻辑与Verilog入门（笔记）.md": """# 数字逻辑：组合逻辑电路设计与 4 位加法器 Verilog 实现

## 1. 组合逻辑设计流程
真值表 → 卡诺图（K-Map）化简最简与或式 → 逻辑门电路 / Verilog 描述 → Testbench 功能仿真。

## 2. 4 位超前进位 / 行波进位加法器示例

```verilog
module full_adder (
    input  wire a,
    input  wire b,
    input  wire cin,
    output wire sum,
    output wire cout
);
    assign sum  = a ^ b ^ cin;
    assign cout = (a & b) | (cin & (a ^ b));
endmodule

module adder_4bit (
    input  wire [3:0] a,
    input  wire [3:0] b,
    input  wire       cin,
    output wire [3:0] sum,
    output wire       cout
);
    wire c1, c2, c3;
    full_adder u0 (.a(a[0]), .b(b[0]), .cin(cin), .sum(sum[0]), .cout(c1));
    full_adder u1 (.a(a[1]), .b(b[1]), .cin(c1),  .sum(sum[1]), .cout(c2));
    full_adder u2 (.a(a[2]), .b(b[2]), .cin(c2),  .sum(sum[2]), .cout(c3));
    full_adder u3 (.a(a[3]), .b(b[3]), .cin(c3),  .sum(sum[3]), .cout(cout));
endmodule
```

## 3. 常见易错点
- 组合逻辑 `always @(*)` 块中所有分支必须完整赋值（补全 `else` / `default`），否则会综合出意外的锁存器（Latch）；
- 组合逻辑使用阻塞赋值 `=`，时序逻辑 `always @(posedge clk)` 使用非阻塞赋值 `<=`。
""",
}

# 种子文件名前缀 → 标准课程名映射，确保每份内置资料都准确归入对应课程
_SEED_COURSE_PREFIXES = (
    ("数据结构", "数据结构"),
    ("操作系统", "操作系统"),
    ("算法设计与分析", "算法设计与分析"),
    ("计算机网络", "计算机网络"),
    ("离散数学", "离散数学"),
    ("大学物理（下）", "大学物理（下）"),
    ("计算机组成原理", "计算机组成原理"),
    ("模拟电子线路", "模拟电子线路"),
    ("电路分析", "电路分析"),
    ("C++程序设计", "C++ 程序设计"),
    ("数字逻辑", "数字逻辑"),
)


def _course_for_seed_file(filename: str) -> str | None:
    for prefix, cname in _SEED_COURSE_PREFIXES:
        if filename.startswith(prefix):
            return cname
    return None


def _doc_type_for_seed_file(filename: str) -> str | None:
    if "试题" in filename or "试卷" in filename:
        return "试题"
    if "笔记" in filename or "速查" in filename or "题解" in filename or "实验指导" in filename:
        return "笔记"
    if "课件" in filename or "讲义" in filename or "实验指导书" in filename:
        return "课件"
    return None


# --- 真实「学习资料」目录的顶层课程名 → demo 用户分配 ---
DEMO1_FOLDERS = {"数据结构", "计算机网络", "数据库", "算法设计与分析",
                 "离散数学", "面向对象编程", "大学物理下", "概率与统计",
                 "计算机导论"}
DEMO2_FOLDERS = {"C++", "模拟电子线路", "电路", "计算机逻辑基础"}

SUPPORTED_EXT = SUPPORTED_EXT  # noqa: PLW0127
CATALOG_FILENAME = "materials_catalog.json"


# ----------------------------- 工具函数 -----------------------------
def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _find_materials_dir() -> Path | None:
    p = _project_root() / "学习资料"
    if p.exists() and p.is_dir():
        return p
    env = (os.environ.get("ZHINAN_MATERIALS_DIR") or settings.zhinan_materials_dir or "").strip()
    if env:
        ep = Path(env)
        if ep.exists() and ep.is_dir():
            return ep
    return None


def _load_catalog(data_dir: str | Path) -> dict | None:
    path = Path(data_dir) / CATALOG_FILENAME
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.exception("catalog.json 解析失败，降级为原始目录扫描")
    return None


def _iter_supported_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() in SUPPORTED_EXT:
            files.append(p)
    files.sort(key=lambda x: str(x))
    return files


def _folder_of(path: Path, root: Path) -> str:
    rel = path.relative_to(root)
    parts = rel.parts
    return parts[0] if parts else ""


def _copy_into_data_area(src: Path, dst_dir: Path, course_folder: str, safe_prefix: str) -> Path:
    dst_course = dst_dir / safe_prefix / course_folder
    dst_course.mkdir(parents=True, exist_ok=True)
    dst = dst_course / src.name
    if dst.exists():
        stem = src.stem
        i = 1
        while True:
            cand = dst_course / f"{stem}__{i}{src.suffix}"
            if not cand.exists():
                dst = cand
                break
            i += 1
    with open(src, "rb") as fr, open(dst, "wb") as fw:
        fw.write(fr.read())
    return dst


def _make_standard_course(folder: str) -> str:
    return FOLDER_COURSE_MAP.get(folder, folder)


def _folder_doc_type_hint(subpath: str) -> str | None:
    """根据子目录名给出资料类型兜底提示（如 PPT与教材 -> 课件，期末试卷/习题 -> 试题）。"""
    low = (subpath or "").lower()
    if any(k in low for k in ("试卷", "试题", "习题", "作业", "真题", "题库")):
        return "试题"
    if any(k in low for k in ("课件", "ppt", "讲义", "slide")):
        return "课件"
    if any(k in low for k in ("复习", "笔记", "总结", "参考")):
        return "笔记"
    return None


# 当真实资料库不含「操作系统」课程时，把 demo1 里原本挂在操作系统下的示例 DDL 平滑映射到真实课程
_DEMO1_DDL_COURSE_FALLBACKS: dict[str, tuple[str, str, str]] = {
    "操作系统 实验3：进程调度模拟": (
        "面向对象程序设计 实验3：多态与虚函数模拟",
        "实现图形类继承体系与虚函数动态绑定，对比静态与动态联编并提交实验报告",
        "面向对象",
    ),
    "操作系统 小论文：虚拟内存与页面置换演进": (
        "数据库系统 课程设计：关系模式规范化与索引优化",
        "设计满足 3NF/BCNF 的校园选课数据库，分析 B+ 树索引与查询优化方案",
        "数据库",
    ),
    "操作系统 实验2：多线程生产者-消费者同步": (
        "面向对象程序设计 实验2：运算符重载与深拷贝",
        "已完成 Complex 与 String 类实现并通过全部单元测试",
        "面向对象",
    ),
}


def _resolve_demo_ddl(title: str, detail: str, keyword: str,
                      courses: list[Course]) -> tuple[str, str, Course | None]:
    course = next((c for c in courses if keyword in (c.name or "")), None)
    if course is None and title in _DEMO1_DDL_COURSE_FALLBACKS:
        fb_title, fb_detail, fb_kw = _DEMO1_DDL_COURSE_FALLBACKS[title]
        fb_course = next((c for c in courses if fb_kw in (c.name or "")), None)
        if fb_course is not None:
            return fb_title, fb_detail, fb_course
    return title, detail, course


# 示例 DDL 来源标记：
# - SEED_DDL_SOURCE ("seed"): 待办未来 DDL，refresh_demo_ddls 会按当前时间重排且保证全部未过期
# - SEED_DONE_SOURCE ("seed_done"): 已完成的历史 DDL，用于呈现学期进度
# - SEED_OVERDUE_SOURCE ("seed_overdue"): 1 条近期逾期补交项，用于展示主页逾期预警体验
SEED_DDL_SOURCE = "seed"
SEED_DONE_SOURCE = "seed_done"
SEED_OVERDUE_SOURCE = "seed_overdue"

DEMO_DDL_SAMPLES: dict[str, list[tuple]] = {
    "demo1": [
        ("数据结构 第6章 图论作业", "习题 6.2、6.5，写出 DFS/BFS 序列与 Dijkstra 最短路径表",
         0, (23, 59), "high", "数据结构"),
        ("数据结构：哈夫曼树 课前小测", "线上限时 20 分钟，范围第5章 5.4 节与 WPL 计算",
         1, (10, 0), "high", "数据结构"),
        ("操作系统 实验3：进程调度模拟", "实现 RR 与优先级调度，对比平均周转时间，提交实验报告",
         2, (23, 59), "high", "操作系统"),
        ("离散数学 小测（第5章 代数系统）", "线下闭卷小测 1 小时，重点群判定与拉格朗日定理",
         3, (14, 0), "high", "离散数学"),
        ("算法设计与分析：动态规划专题作业", "DP 6 道典型题（背包/LCS/编辑距离），附状态转移方程",
         5, (23, 59), "high", "算法设计"),
        ("计算机网络：传输层 TCP 拥塞控制习题", "学习通第4章作业，含慢开始与快恢复计算题",
         7, (23, 59), "medium", "计算机网络"),
        ("大学物理（下）：电磁感应章习题", "习题册 11.5、11.7、11.12，动生与感生电动势计算",
         10, (23, 59), "medium", "大学物理"),
        ("操作系统 小论文：虚拟内存与页面置换演进", "3000 字，对比 FIFO / LRU / Clock 缺页率，查重低于 15%",
         14, (23, 59), "medium", "操作系统"),
        ("小组展示：最短路径算法在校园导航中的应用", "PPT + 10 分钟课堂汇报",
         19, (23, 59), "low", "数据结构"),
    ],
    "demo2": [
        ("计算机组成原理：Cache 映射方式习题", "习题 4.2、4.6，画出直接/组相联地址划分",
         1, (23, 59), "high", "计算机组成"),
        ("模拟电子线路：单管放大电路仿真", "Multisim 仿真波形 + 静态工作点实验报告",
         4, (23, 59), "high", "模拟电子"),
        ("电路分析：戴维南定理习题", "习题 2.3–2.8，含受控源外加电源法求 Req",
         6, (23, 59), "medium", "电路"),
        ("C++ 程序设计：实验四 类与对象", "提交 IntBuffer 深拷贝/移动语义源码与运行截图",
         9, (23, 59), "medium", "C++"),
        ("数字逻辑：组合逻辑电路设计", "用 Verilog 实现 4 位加法器并附 Testbench 仿真波形",
         13, (23, 59), "low", "数字逻辑"),
    ],
}

DEMO_OVERDUE_SAMPLES: dict[str, list[tuple]] = {
    "demo1": [
        ("计算机网络：Wireshark 抓包实验预习报告", "整理 TCP 三次握手与四次挥手抓包过滤规则（允许补交至明天）",
         -1, (22, 0), "high", "计算机网络"),
    ],
}

DEMO_DONE_DDL_SAMPLES: dict[str, list[tuple]] = {
    "demo1": [
        ("数据结构 实验2：二叉树链式存储与非递归遍历", "已完成代码提交并通过 10/10 测试用例",
         -8, (23, 59), "high", "数据结构"),
        ("操作系统 实验2：多线程生产者-消费者同步", "使用 POSIX 信号量与互斥锁完成并发测试",
         -6, (23, 59), "high", "操作系统"),
        ("离散数学 第3章 关系与等价类作业", "纸质作业已交至助教处",
         -4, (18, 0), "medium", "离散数学"),
        ("算法设计与分析：分治法与主定理习题", "已完成主定理推导与归并逆序对代码",
         -2, (23, 59), "medium", "算法设计"),
    ],
    "demo2": [
        ("计算机组成原理 实验1：定点数加减与溢出检测", "已在实验平台提交测试报告",
         -5, (23, 59), "high", "计算机组成"),
        ("C++ 程序设计：实验三 函数重载与引用", "源码已提交至课程仓库",
         -3, (23, 59), "medium", "C++"),
    ],
}


def _demo_due(now: datetime, days: int, hour: int, minute: int) -> datetime:
    """示例任务的截止时间：now 之后第 days 天的 hour:minute。「今天」那条如果离截止不到 2 小时，
    就挪到明天中午，免得一打开看到的已经是逾期任务。"""
    due = (now + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if days == 0 and due - now < timedelta(hours=2):
        due = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return due


def refresh_demo_ddls(db: Session, now: datetime | None = None,
                      usernames: set[str] | None = None) -> int:
    """把演示账号的示例 DDL 重排到「相对现在」的日期上，返回重新创建的条数。"""
    now = now or datetime.now()
    created = 0
    for account in TEST_ACCOUNTS:
        if usernames is not None and account["username"] not in usernames:
            continue
        samples = DEMO_DDL_SAMPLES.get(account["username"])
        if not samples:
            continue
        user = db.query(User).filter_by(username=account["username"]).first()
        if user is None:
            continue
        stale = [row.id for row in db.query(DDL.id).filter_by(user_id=user.id, source=SEED_DDL_SOURCE).all()]
        if stale:
            db.query(Notification).filter(Notification.user_id == user.id,
                                          Notification.ddl_id.in_(stale)).delete(synchronize_session=False)
            db.query(DDL).filter(DDL.id.in_(stale)).delete(synchronize_session=False)
        courses = db.query(Course).filter_by(user_id=user.id).all()
        for title, detail, days, clock, priority, keyword in samples:
            r_title, r_detail, course = _resolve_demo_ddl(title, detail, keyword, courses)
            db.add(DDL(user_id=user.id, course_id=course.id if course else None,
                       title=r_title, detail=r_detail, due_at=_demo_due(now, days, *clock),
                       priority=priority, source=SEED_DDL_SOURCE))
            created += 1
    db.commit()
    logger.info("演示账号的示例 DDL 已按当前日期重排：共 %d 条", created)
    return created


# ----------------------------- 目录 / catalog 入库 -----------------------------
async def _ingest_from_catalog(db: Session, user: User, catalog: dict, scope: str,
                               scope_prefix: str, data_dir: Path,
                               max_per_user: int | None = None) -> int:
    uploads_dir = Path(data_dir) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    user_node = catalog.get(scope) or {}
    courses: dict = user_node.get("courses") or {}
    entries: list[tuple[str, dict]] = []
    for course_name, items in courses.items():
        for it in items:
            entries.append((course_name, it))
    entries.sort(key=lambda t: (t[0], t[1].get("relative_path", "")))

    succeeded = failed = 0
    for course_name, it in entries:
        if max_per_user and succeeded >= max_per_user:
            break
        src_path = it.get("path") or it.get("full_path") or ""
        filename = it.get("filename") or Path(src_path).name
        if not src_path or not os.path.exists(src_path) or Path(filename).suffix.lower() not in SUPPORTED_EXT:
            failed += 1
            continue
        try:
            dst = _copy_into_data_area(Path(src_path), uploads_dir, course_name, scope_prefix)
            await ingest_file(db, user.id, str(dst), filename,
                              forced_course_name=course_name,
                              forced_doc_type=it.get("doc_type"),
                              original_source_path=Path(src_path),
                              use_llm=False)
            db.commit()
            succeeded += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("catalog 资料入库失败，写入元数据占位：%s → %s", filename, exc)
            try:
                course_obj = get_or_create_course(db, user.id, course_name)
                row = DocumentFile(
                    user_id=user.id, course_id=course_obj.id if course_obj else None,
                    filename=filename, file_type=Path(filename).suffix.lower().lstrip("."),
                    size=os.path.getsize(src_path) if os.path.exists(src_path) else 0,
                    stored_path=str(dst),
                    content=f"文件名：{filename}\n所属课程：{course_name}\n入库异常：{exc!s}",
                    outline="[]",
                    tags=json.dumps({"course": course_name, "type": it.get("doc_type") or "资料",
                                     "keywords": [], "sections": []}, ensure_ascii=False),
                    status="metadata_only", chunk_count=0,
                )
                db.add(row)
                db.commit()
                succeeded += 1
            except Exception:  # noqa: BLE001
                failed += 1
    logger.info("用户 %s 基于 catalog 入库：成功 %d 份，跳过 %d 份", user.username, succeeded, failed)
    return succeeded


async def _ingest_folder(db: Session, user: User, materials_dir: Path,
                         scope_folders: set[str], scope_prefix: str,
                         data_dir: Path, max_per_user: int | None = None) -> int:
    uploads_dir = Path(data_dir) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    succeeded, failed = 0, 0
    for src in _iter_supported_files(materials_dir):
        folder = _folder_of(src, materials_dir)
        if folder not in scope_folders:
            continue
        if max_per_user and succeeded >= max_per_user:
            break
        try:
            dst = _copy_into_data_area(src, uploads_dir, folder, scope_prefix)
            rel_sub = "/".join(src.relative_to(materials_dir).parts[1:-1])
            await ingest_file(
                db, user.id, str(dst), src.name,
                forced_course_name=_make_standard_course(folder),
                forced_doc_type=_folder_doc_type_hint(rel_sub),
                original_source_path=str(src),
                use_llm=False,
            )
            db.commit()
            succeeded += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            logger.warning("种子资料入库失败（已跳过）：%s → %s", src.name, exc)
    logger.info("用户 %s 真实资料入库：成功 %d 份，跳过 %d 份", user.username, succeeded, failed)
    return succeeded


# ----------------------------- 多格式真实感课件生成器 -----------------------------
def _wrap_cn_lines(text: str, max_units: float = 36.0) -> list[str]:
    """按视觉字符宽度折行（中文计 1.0，ASCII 计 0.55），保证 PDF 排版整齐不越界。"""
    out: list[str] = []
    for raw in text.strip().splitlines():
        para = raw.strip()
        if not para:
            continue
        buf: list[str] = []
        width = 0.0
        for ch in para:
            w = 0.55 if ord(ch) < 128 else 1.0
            if width + w > max_units and buf:
                out.append("".join(buf))
                buf = [ch]
                width = w
            else:
                buf.append(ch)
                width += w
        if buf:
            out.append("".join(buf))
    return out


def _write_structured_pdf(dest: Path, course_header: str,
                          pages: list[tuple[str, list[tuple[str, str]]]]) -> bool:
    """用 MuPDF 内置 CJK 字体 + TextWriter 生成字体内嵌的多页讲义 PDF（体积精简、pdf.js 清晰渲染）。"""
    try:
        import pymupdf
    except Exception:  # noqa: BLE001
        return False
    doc = pymupdf.open()
    cjk = pymupdf.Font("cjk")
    accent = (0.42, 0.27, 0.61)     # 二月兰主紫 #6B469B
    muted = (0.45, 0.45, 0.52)
    ink = (0.14, 0.14, 0.18)
    for page_idx, (banner, sections) in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)
        # 顶栏装饰线与课程眉标
        page.draw_line((48, 44), (547, 44), color=accent, width=1.4)
        page.draw_line((48, 792), (547, 792), color=(0.86, 0.85, 0.90), width=0.6)
        tw_muted = pymupdf.TextWriter(page.rect)
        tw_muted.append((48, 36), course_header, font=cjk, fontsize=9.5)
        tw_muted.append((48, 810), "知南·Echo 课程讲义（原创教学整理）", font=cjk, fontsize=9.0)
        tw_muted.append((486, 810), f"第 {page_idx} / {len(pages)} 页", font=cjk, fontsize=9.5)
        tw_muted.write_text(page, color=muted)

        tw_head = pymupdf.TextWriter(page.rect)
        y = 80.0
        tw_head.append((48, y), banner, font=cjk, fontsize=17.5)
        tw_head.write_text(page, color=accent)
        y += 32.0

        tw_sec = pymupdf.TextWriter(page.rect)
        tw_body = pymupdf.TextWriter(page.rect)
        for sec_title, body in sections:
            if y > 740:
                break
            tw_sec.append((48, y), sec_title, font=cjk, fontsize=13.5)
            y += 23.0
            for line in _wrap_cn_lines(body, 38.0):
                if y > 768:
                    break
                tw_body.append((54, y), line, font=cjk, fontsize=11.0)
                y += 19.0
            y += 14.0
        tw_sec.write_text(page, color=ink)
        tw_body.write_text(page, color=(0.20, 0.20, 0.25))
    doc.subset_fonts()
    doc.save(str(dest), garbage=3, deflate=True)
    doc.close()
    return True


def _write_structured_docx(dest: Path, title: str,
                           sections: list[tuple[str, str]],
                           table: tuple[list[str], list[list[str]]] | None = None) -> bool:
    try:
        from docx import Document
    except Exception:  # noqa: BLE001
        return False
    d = Document()
    d.add_heading(title, level=1)
    for h, body in sections:
        d.add_heading(h, level=2)
        for para in body.strip().split("\n\n"):
            if para.strip():
                d.add_paragraph(para.strip())
    if table is not None:
        headers, rows_data = table
        tbl = d.add_table(rows=1 + len(rows_data), cols=len(headers))
        for j, text in enumerate(headers):
            tbl.rows[0].cells[j].text = text
        for i, row in enumerate(rows_data, start=1):
            for j, text in enumerate(row):
                tbl.rows[i].cells[j].text = text
    d.save(str(dest))
    return True


def _write_structured_pptx(dest: Path, slides: list[tuple[str, str]]) -> bool:
    try:
        from pptx import Presentation
    except Exception:  # noqa: BLE001
        return False
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for title, body in slides:
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
    prs.save(str(dest))
    return True


# ───────────────────────── 具体多格式课件内容定义 ─────────────────────────

def _write_demo_pdf(dest: Path) -> bool:
    """《数据结构-第5章-树与二叉树（课件）.pdf》（4 页完整讲义）。"""
    pages = [
        (
            "第5章 树与二叉树 — 基本概念与性质",
            [
                ("5.1 树的基本概念与术语",
                 "树是 n(n>=0) 个结点的有限集合。结点的度是其拥有的子树数；树的度是树内各结点度的最大值。"
                 "度为 0 的结点称为叶子（终端结点），度不为 0 的称为分支结点。森林是 m 棵互不相交的树的集合。"),
                ("5.2 二叉树的五大核心性质",
                 "性质1：在二叉树的第 i 层上至多有 2^(i-1) 个结点（i>=1）。\n"
                 "性质2：深度为 k 的二叉树至多有 2^k - 1 个结点（满二叉树取等号）。\n"
                 "性质3：对任何非空二叉树，若叶子结点数为 n0，度为 2 的结点数为 n2，则必有 n0 = n2 + 1。\n"
                 "性质4：具有 n 个结点的完全二叉树的深度为 floor(log2 n) + 1。\n"
                 "性质5：完全二叉树按层序从 1 编号，结点 i 的双亲为 floor(i/2)，左孩子 2i，右孩子 2i+1。"),
            ],
        ),
        (
            "5.3 二叉树的遍历与线索化",
            [
                ("四种基本遍历次序",
                 "先序遍历（NLR）：访问根结点 → 先序遍历左子树 → 先序遍历右子树。\n"
                 "中序遍历（LNR）：中序遍历左子树 → 访问根结点 → 中序遍历右子树。\n"
                 "后序遍历（LRN）：后序遍历左子树 → 后序遍历右子树 → 访问根结点。\n"
                 "层序遍历：自上而下、自左而右逐层访问，借助先进先出队列（Queue）实现。"),
                ("遍历序列重构唯一性与非递归实现",
                 "已知「中序 + 先序」或「中序 + 后序」或「中序 + 层序」均可唯一确定一棵二叉树；"
                 "仅已知「先序 + 后序」不能唯一确定二叉树（无法区分单孩子在左还是在右）。\n"
                 "非递归中序遍历借助显式栈：一路向左入栈，栈顶出栈访问后转向其右子树。"),
                ("线索二叉树（Threaded Binary Tree）",
                 "n 个结点的二叉链表共有 n+1 个空链域。利用空左指针存前驱线索、空右指针存后继线索，"
                 "并增设 ltag / rtag 标志位，可将查找前驱后继的开销降至 O(1)。"),
            ],
        ),
        (
            "5.4 哈夫曼树与前缀编码",
            [
                ("带权路径长度 WPL 与哈夫曼树构造",
                 "哈夫曼树又称最优二叉树，是所有含 n 个带权叶结点的二叉树中带权路径长度 WPL = sum(w_i * l_i) 最小的一棵。\n"
                 "贪心构造步骤：每次从森林中选出两棵根结点权值最小的树作为左右子树合并为新树，新树根权值为二者之和，重复 n-1 次。\n"
                 "n 个叶结点构造的哈夫曼树共有 2n-1 个结点，且不存在度为 1 的结点。"),
                ("哈夫曼编码（前缀编码）",
                 "左分支标 0、右分支标 1，从根到各叶结点的路径即为该字符编码。由于字符均在叶结点，"
                 "任一字符编码都不是另一字符编码的前缀，译码无二义性且平均编码长度最短。"),
            ],
        ),
        (
            "5.5 树、森林与二叉树的相互转换",
            [
                ("孩子兄弟表示法",
                 "每个结点设两个指针：firstchild 指向第一个孩子，nextsibling 指向右兄弟。"
                 "该存储结构天然对应一棵二叉链表，是树与森林转二叉树的桥梁。"),
                ("转换规则与遍历对应关系",
                 "树转二叉树：加兄弟连线 → 仅保留长子连线 → 顺时针旋转 45 度。\n"
                 "森林转二叉树：先把各棵树转为二叉树，再依次将后一棵二叉树的根挂在前一棵二叉树根的右子树上。\n"
                 "重要考点：树的先根遍历 = 对应二叉树的先序遍历；树的后根遍历 = 对应二叉树的中序遍历；"
                 "森林的先序遍历 = 二叉树先序遍历；森林的中序遍历 = 二叉树中序遍历。"),
            ],
        ),
    ]
    return _write_structured_pdf(dest, "数据结构 · 第5章 树与二叉树", pages)


def _write_net_tcp_pdf(dest: Path) -> bool:
    """《计算机网络-第4章-运输层与TCP拥塞控制（课件）.pdf》（3 页）。"""
    pages = [
        (
            "第4章 运输层 — UDP 与 TCP 协议核心对比",
            [
                ("4.1 运输层端口与复用分用",
                 "运输层为运行在不同主机上的应用进程提供端到端逻辑通信。IP 负责主机到主机，端口负责进程到进程。"
                 "熟知端口号：HTTP(80)、HTTPS(443)、DNS(53)、SSH(22)、SMTP(25)。"),
                ("4.2 UDP 与 TCP 对比",
                 "UDP：无连接、尽最大努力交付、面向报文（不拆不合）、首部仅 8 字节、无拥塞控制，适合 DNS 与实时音视频。\n"
                 "TCP：面向连接、可靠交付、面向字节流、全双工、首部固定 20 字节（最长 60 字节），支持流量控制与拥塞控制。"),
            ],
        ),
        (
            "4.3 TCP 连接管理：三次握手与四次挥手",
            [
                ("三次握手建立连接",
                 "1) 客户端发 SYN=1, seq=x（进入 SYN-SENT）。\n"
                 "2) 服务端回 SYN=1, ACK=1, seq=y, ack=x+1（进入 SYN-RCVD）。\n"
                 "3) 客户端发 ACK=1, seq=x+1, ack=y+1（双方进入 ESTABLISHED）。\n"
                 "为何不能二次握手？防止已失效的旧连接请求报文突然到达服务端导致单向空等资源浪费。"),
                ("四次挥手释放连接与 TIME_WAIT",
                 "因 TCP 全双工，主动方发 FIN 后服务端可能仍有未发送数据，故需先回 ACK（半关闭状态），待数据发完再发 FIN。\n"
                 "主动关闭方收到 FIN 并回复最后一个 ACK 后进入 TIME_WAIT 等待 2MSL（最大报文段生存时间的 2 倍），"
                 "确保最后一个 ACK 丢失时能重传，并避免旧连接迟到报文干扰新连接。"),
            ],
        ),
        (
            "4.4 TCP 流量控制与拥塞控制（AIMD）",
            [
                ("滑动窗口与流量控制",
                 "接收方在 TCP 首部窗口字段通告接收窗口 rwnd，发送方发送窗口取 min(rwnd, cwnd)，防止发送过快淹没接收缓存。"),
                ("拥塞控制四阶段",
                 "1) 慢开始（Slow Start）：初始 cwnd = 1 MSS，每收到一个 ACK 加 1（每 RTT 翻倍指数增长），直至达到慢开始门限 ssthresh。\n"
                 "2) 拥塞避免（Congestion Avoidance）：cwnd >= ssthresh 后每 RTT 线性加 1（加法增大）。\n"
                 "3) 超时重传：将 ssthresh 设为当前 cwnd/2，cwnd 骤降回 1，重新进入慢开始。\n"
                 "4) 快重传与快恢复（TCP Reno）：连续收到 3 个重复 ACK 时立即重传缺失段，ssthresh = cwnd/2，cwnd = ssthresh，直接执行拥塞避免。"),
            ],
        ),
    ]
    return _write_structured_pdf(dest, "计算机网络 · 第4章 运输层与 TCP", pages)


def _write_physics_em_pdf(dest: Path) -> bool:
    """《大学物理（下）-第11章-电磁感应与麦克斯韦方程组（课件）.pdf》（3 页）。"""
    pages = [
        (
            "第11章 电磁感应 — 法拉第定律与楞次定律",
            [
                ("11.1 法拉第电磁感应定律",
                 "穿过闭合回路的磁通量 Φ_m 发生变化时，回路中产生感应电动势 ε = - dΦ_m / dt；"
                 "对 N 匝密绕线圈，磁通链 Ψ = N Φ_m，总感应电动势 ε = - dΨ / dt。\n"
                 "感应电荷量 q = |ΔΨ| / R，仅取决于初末磁通链变化量与回路电阻，与变化快慢无关。"),
                ("11.2 楞次定律",
                 "感应电流的方向总是使其激发的磁场去阻碍引起感应电流的磁通量变化（增反减同、来拒去留），"
                 "本质上是能量守恒定律在电磁感应中的体现。"),
            ],
        ),
        (
            "11.3 动生电动势与感生电动势",
            [
                ("动生电动势（洛伦兹力非静电力）",
                 "导体在恒定磁场中切割磁感线运动时，ε = ∫ (v × B) · dl。\n"
                 "高频例题：长为 L 的金属棒绕一端以角速度 ω 在垂直匀强磁场 B 中匀速转动，棒两端感应电动势 ε = (1/2) B ω L^2。"),
                ("感生电动势与涡旋电场",
                 "磁场随时间变化激发感生（涡旋）电场 E_i，其环流 ∮ E_i · dl = - dΦ_m / dt != 0，是非保守场。\n"
                 "长直螺线管内匀强磁场以 dB/dt 变化时，由对称性可得管内 r 处 E_i = (r/2)|dB/dt|，管外 r 处 E_i = (R^2 / 2r)|dB/dt|。"),
            ],
        ),
        (
            "11.4 自感、磁能与麦克斯韦方程组",
            [
                ("自感系数与磁场能量",
                 "自感系数 L = Ψ / I，长直螺线管自感 L = μ0 n^2 V。自感电动势 ε_L = - L (dI / dt)。\n"
                 "载流线圈储存磁能 W_m = (1/2) L I^2；磁场能量密度 w_m = B^2 / (2 μ0)。"),
                ("位移电流与麦克斯韦方程组（积分形式）",
                 "麦克斯韦引入位移电流 I_d = dΦ_D / dt 修正安培环路定理，揭示变化电场同样激发磁场：\n"
                 "1) 电场高斯定理：∯ D · dS = ∑ q_0\n"
                 "2) 磁场高斯定理：∯ B · dS = 0\n"
                 "3) 法拉第电磁感应定律：∮ E · dl = - dΦ_B / dt\n"
                 "4) 全电流安培环路定理：∮ H · dl = ∑ I_0 + dΦ_D / dt"),
            ],
        ),
    ]
    return _write_structured_pdf(dest, "大学物理（下） · 第11章 电磁感应", pages)


def _write_coco_cache_pdf(dest: Path) -> bool:
    """demo2：《计算机组成原理-第4章-存储系统（课件）.pdf》（3 页）。"""
    pages = [
        (
            "第4章 存储系统 — 层次结构与局部性原理",
            [
                ("4.1 存储器层次结构",
                 "寄存器 → 高速缓存 Cache → 主存（DRAM）→ 辅存（SSD/HDD）。自顶向下速度变慢、容量变大、位价降低。\n"
                 "Cache-主存层次由硬件透明管理以解决速度瓶颈；主存-辅存层次由 OS 与 MMU 协同管理以扩展逻辑容量。"),
                ("4.2 程序局部性原理",
                 "时间局部性：刚被访问过的指令或数据很可能在不久后再次被访问（如循环体变量）。\n"
                 "空间局部性：刚被访问单元邻近地址的单元很可能很快被访问（如顺序数组遍历）。"),
            ],
        ),
        (
            "4.3 Cache 三种地址映射与替换写策略",
            [
                ("直接映射 / 全相联 / 组相联",
                 "直接映射：主存块号 mod Cache 行数，地址 = 标记 Tag + 行号 + 块内地址；硬件简单但冲突抖动率高。\n"
                 "全相联映射：主存块可放入任意 Cache 行，地址 = 标记 Tag + 块内地址；冲突率最低但比较电路开销大。\n"
                 "k 路组相联映射：组间直接映射、组内全相联，地址 = 标记 + 组号 + 块内地址，工程最常用（如 4 路/8 路）。"),
                ("替换算法与写策略",
                 "替换策略：RAND 随机、FIFO 先进先出、LRU 最近最少使用（命中率最高）。\n"
                 "写策略：写直达（Write-Through，同时更新 Cache 和主存）与写回（Write-Back，设脏位 Dirty Bit，替换时才写回主存）。"),
            ],
        ),
        (
            "4.4 Cache 命中率、TLB 与主存扩展",
            [
                ("命中率与平均访问时间",
                 "命中率 h = N_c / (N_c + N_m)。同时访问型平均访存时间 t_a = h * t_c + (1 - h) * t_m；"
                 "先访问 Cache 再访主存型 t_a = t_c + (1 - h) * t_m。"),
                ("主存芯片扩展与 DRAM 刷新",
                 "SRAM 靠触发器存数据无需刷新（做 Cache）；DRAM 靠电容电荷存数据，需在 2ms 内按行刷新（集中/分散/异步）。\n"
                 "存储器扩展：位扩展增加数据总线位宽，字扩展增加地址空间容量，字位同时扩展需配齐片选译码器。"),
            ],
        ),
    ]
    return _write_structured_pdf(dest, "计算机组成原理 · 第4章 存储系统", pages)


def _write_demo_docx(dest: Path) -> bool:
    """《操作系统-第3章-进程管理（讲义）.docx》。"""
    sections = [
        ("3.1 进程的基本概念与状态转换",
         "进程是程序在某数据集合上的一次执行过程，是系统进行资源分配和独立调度的基本单位。进程由程序段、数据段和进程控制块（PCB）三部分组成，其中 PCB 是进程存在的唯一标志。\n\n"
         "三态模型包括就绪态、运行态和阻塞态；五态模型进一步增加创建态和终止态。注意：就绪态与运行态之间可双向转换，阻塞态只能转为就绪态而不能直接转为运行态。"),
        ("3.2 进程同步、互斥与信号量机制",
         "临界资源一次仅允许一个进程访问。信号量 S 表示可用资源数目：P(S) / wait 使 S 减 1，若 S < 0 则阻塞入队；V(S) / signal 使 S 加 1，若 S <= 0 则唤醒一个等待进程。\n\n"
         "经典生产者-消费者问题需设置 3 个信号量：互斥信号量 mutex = 1、空槽位数 empty = n、满槽位数 full = 0。切记：先申请同步信号量（empty/full），再申请互斥信号量（mutex），颠倒顺序会导致死锁！"),
        ("3.3 死锁与银行家算法",
         "死锁产生的四个必要条件：互斥条件、请求和保持条件、不可剥夺条件、循环等待条件。处理策略分为预防（如按资源编号有序申请破坏循环等待）、避免（银行家算法仅在分配后仍存在安全序列时批准请求）、检测与解除（资源分配图化简、撤销或回滚进程）。"),
        ("3.4 处理器调度与线程模型",
         "线程是进程内的执行实体，成为现代操作系统独立调度的基本单位。同进程内的多个线程共享地址空间与打开文件，仅各自独占寄存器上下文与栈空间，切换开销远小于进程。"),
    ]
    table = (
        ["调度算法", "是否抢占", "是否可能饥饿", "核心优缺点与适用场景"],
        [
            ["FCFS 先来先服务", "非抢占", "否", "实现简单但护航效应明显，不利于短作业"],
            ["SJF / SRTF 短作业优先", "可选", "是", "平均等待时间理论最优，长作业易饥饿"],
            ["RR 时间片轮转", "抢占", "否", "响应快且公平，时间片过大退化为 FCFS，过小切换开销大"],
            ["HRRN 高响应比优先", "非抢占", "否", "响应比=(等待+服务)/服务，兼顾短作业与防饥饿"],
            ["MLFQ 多级反馈队列", "抢占", "极低", "优先级递减、时间片递增，通用操作系统主流方案"],
        ],
    )
    return _write_structured_docx(dest, "第3章 进程管理（课程讲义）", sections, table)


def _write_os_lab3_docx(dest: Path) -> bool:
    """《操作系统-实验三-进程调度模拟（实验指导书）.docx》。"""
    sections = [
        ("一、实验目的",
         "深入理解操作系统中时间片轮转（RR）与动态优先级调度算法的执行流程，通过编程模拟就绪队列切换过程，量化对比不同算法下的平均周转时间与带权平均周转时间。"),
        ("二、实验任务要求",
         "1. 定义进程控制块（PCB）结构体，至少包含进程号 PID、到达时间、需要服务时间、剩余时间、优先级与当前状态。\n\n"
         "2. 实现时间片轮转调度（分别测试时间片 q = 2 与 q = 4）以及抢占式优先级调度，打印每个时刻的进程切换甘特图。\n\n"
         "3. 输出每个进程的完成时间、周转时间 T 与带权周转时间 W = T / T_s，并在实验报告中分析时间片大小对上下文切换次数和响应延迟的影响。"),
        ("三、提交清单与注意事项",
         "请将源代码（C / C++ / Python 均可）与 PDF 格式实验报告打包为 `学号_姓名_实验三.zip` 提交至课程平台，报告须包含至少 5 个并发进程的完整测试样例输出截图。"),
    ]
    table = (
        ["评分维度", "分值", "考核要点"],
        [
            ["PCB 与就绪队列建模", "20 分", "状态机流转准确，边界到达时刻处理无误"],
            ["RR 与优先级算法实现", "40 分", "正确输出甘特图、完成时间与周转指标"],
            ["时间片对比实验分析", "25 分", "结合数据图表说明 q=2 与 q=4 的权衡"],
            ["代码规范与报告排版", "15 分", "注释清晰、结构完整、无抄袭雷同"],
        ],
    )
    return _write_structured_docx(dest, "操作系统实验三：进程调度模拟（实验指导书）", sections, table)


def _write_analog_docx(dest: Path) -> bool:
    """demo2：《模拟电子线路-单管放大电路分析（讲义）.docx》。"""
    sections = [
        ("一、静态工作点（Q 点）分析",
         "画直流通路时将耦合电容与旁路电容视为开路。合理设置静态工作点（I_BQ, I_CQ, U_CEQ）使晶体管处于放大区中央，避免输入信号较大时出现截止失真（Q 点过低）或饱和失真（Q 点过高）。"),
        ("二、微变等效电路与动态参数",
         "画交流通路时将大容量电容和直流电源视为短路，用输入电阻 r_be 与受控电流源 β·i_b 替代晶体管，进而计算电压放大倍数 A_u、输入电阻 R_i 与输出电阻 R_o。"),
        ("三、Multisim 仿真实验要点",
         "输入 1kHz、10mV 正弦波，使用双踪示波器同时观测输入与输出波形的相位关系与峰峰值；调大基极偏置电阻观察截止失真，调小偏置电阻观察饱和失真。"),
    ]
    table = (
        ["基本组态", "电压放大能力", "输入电阻 R_i", "输出电阻 R_o", "典型应用"],
        [
            ["共射极（CE）", "强（反相）", "中等", "较大", "多级放大电路中间级"],
            ["共集电极（CC / 射随器）", "接近 1（同相）", "很大", "很小", "输入缓冲级、输出级"],
            ["共基极（CB）", "强（同相）", "很小", "较大", "高频放大、宽带电路"],
        ],
    )
    return _write_structured_docx(dest, "模拟电子线路：单管放大电路分析讲义", sections, table)


def _write_demo_pptx(dest: Path) -> bool:
    """《算法设计与分析-动态规划专题（课件）.pptx》（5 页）。"""
    slides = [
        ("动态规划核心三要素",
         "• 最优子结构：原问题的最优解包含其子问题的最优解。\n"
         "• 重叠子问题：暴力递归会反复求解相同子状态，用 DP 表自底向上记忆化消除冗余。\n"
         "• 无后效性：当前状态一旦确定，后续决策只依赖当前状态，与到达该状态的历史路径无关。"),
        ("0-1 背包与完全背包状态转移",
         "• 0-1 背包（每件最多选 1 次）：dp[j] = max(dp[j], dp[j - w[i]] + v[i])，一维滚动数组容量 j 必须逆序遍历。\n"
         "• 完全背包（每件可选无限次）：一维滚动数组容量 j 正序遍历。\n"
         "• 初始化要点：求「恰好装满」时 dp[0]=0 其余为 -∞；求「不超过容量最大价值」时全部初始化为 0。"),
        ("最长公共子序列（LCS）与编辑距离",
         "• LCS 转移：若 A[i]==B[j] 则 dp[i][j] = dp[i-1][j-1] + 1，否则取 max(dp[i-1][j], dp[i][j-1])，复杂度 O(mn)。\n"
         "• 编辑距离（Levenshtein）：支持插入、删除、替换三种操作，取三者转移最小值 + 1。\n"
         "• 路径还原：反向追踪 dp 表即可还原出具体公共子序列。"),
        ("区间 DP 与树形 DP 模板",
         "• 区间 DP（如矩阵链乘、石子合并）：按区间长度 len 从小到大枚举，再枚举分割点 k。\n"
         "  转移式：dp[l][r] = min(dp[l][k] + dp[k+1][r] + cost(l, r))，复杂度 O(n^3)。\n"
         "• 树形 DP（如没有上司的舞会）：后序遍历子树，维护选/不选当前结点的双状态 dp[u][0/1]。"),
        ("动态规划 vs 贪心 vs 分治总结",
         "• 分治法：子问题相互独立、无重叠（归并排序、快速排序、FFT）。\n"
         "• 贪心法：局部最优直接导向全局最优，无需回溯（活动选择、哈夫曼编码、Kruskal）。\n"
         "• 动态规划：子问题高度重叠且局部最优不保证全局最优，需综合所有子状态求极值。"),
    ]
    return _write_structured_pptx(dest, slides)


def _write_discrete_pptx(dest: Path) -> bool:
    """《离散数学-第5章-代数系统与群论（课件）.pptx》（4 页）。"""
    slides = [
        ("5.1 代数系统与二元运算性质",
         "• 代数系统 <S, *>：非空集合 S 配上封闭的二元运算 *。\n"
         "• 运算性质：结合律、交换律、幂等律、分配律、吸收律。\n"
         "• 特异元素：幺元（单位元）e 满足 e*x = x*e = x（若存在必唯一）；零元 θ；逆元 x^-1 满足 x * x^-1 = e。"),
        ("5.2 半群、独异点与群的定义",
         "• 半群 <S, *>：封闭 + 结合律。\n"
         "• 独异点（含幺半群）：半群 + 存在幺元 e。\n"
         "• 群 <G, *>：独异点 + 每个元素均有逆元。\n"
         "• 阿贝尔群（交换群）：满足交换律的群。群的运算表（凯莱表）每行每列都是 G 的一个置换。"),
        ("5.3 子群判定定理与循环群",
         "• 子群充要条件（一步判定）：非空子集 H ⊆ G 是子群 ⇔ ∀a, b ∈ H，均有 a * b^-1 ∈ H。\n"
         "• 有限子集判定：若 H 非空有限，只需检验运算封闭即可。\n"
         "• 循环群：存在生成元 g 使得 G = <g>；所有循环群都是阿贝尔群。"),
        ("5.4 陪集与拉格朗日定理",
         "• 设 H 是有限群 G 的子群，左陪集 aH = {a*h | h ∈ H}，各陪集要么相等要么互不相交，且大小均等于 |H|。\n"
         "• 拉格朗日定理：|H| 整除 |G|，且 |G| = |H| · [G:H]。\n"
         "• 重要推论：素数阶群必为循环群，且没有非平凡真子群；任意元素的阶整除群的阶 |G|。"),
    ]
    return _write_structured_pptx(dest, slides)


async def _seed_fallback_md(db: Session, user: User, docs: dict[str, str],
                            scope_prefix: str, data_dir: Path | str) -> None:
    """内置原创多格式课件入库：demo1 生成 14 份（6 门课含 PDF/DOCX/PPTX/MD），demo2 生成 6 份（5 门课含 PDF/DOCX/MD）。"""
    seed_dir = Path(data_dir) / "seed_files" / scope_prefix
    seed_dir.mkdir(parents=True, exist_ok=True)
    replaced_md: set[str] = set()

    if scope_prefix == "demo1":
        multi_specs = [
            ("数据结构-第5章-树与二叉树（课件）.pdf", _write_demo_pdf, "数据结构-第5章-树与二叉树（课件）.md", "数据结构", "课件"),
            ("计算机网络-第4章-运输层与TCP拥塞控制（课件）.pdf", _write_net_tcp_pdf, "", "计算机网络", "课件"),
            ("大学物理（下）-第11章-电磁感应与麦克斯韦方程组（课件）.pdf", _write_physics_em_pdf, "", "大学物理（下）", "课件"),
            ("操作系统-第3章-进程管理（讲义）.docx", _write_demo_docx, "操作系统-第3章-进程管理（课件）.md", "操作系统", "课件"),
            ("操作系统-实验三-进程调度模拟（实验指导书）.docx", _write_os_lab3_docx, "", "操作系统", "资料"),
            ("算法设计与分析-动态规划专题（课件）.pptx", _write_demo_pptx, "", "算法设计与分析", "课件"),
            ("离散数学-第5章-代数系统与群论（课件）.pptx", _write_discrete_pptx, "", "离散数学", "课件"),
        ]
    elif scope_prefix == "demo2":
        multi_specs = [
            ("计算机组成原理-第4章-存储系统（课件）.pdf", _write_coco_cache_pdf, "计算机组成原理-第4章-存储系统（课件）.md", "计算机组成原理", "课件"),
            ("模拟电子线路-单管放大电路分析（讲义）.docx", _write_analog_docx, "", "模拟电子线路", "课件"),
        ]
    else:
        multi_specs = []

    for fname, builder, replaces, cname, dtype in multi_specs:
        dest = seed_dir / fname
        try:
            if builder(dest):
                await ingest_file(db, user.id, str(dest), fname,
                                  forced_course_name=cname, forced_doc_type=dtype, use_llm=False)
                if replaces:
                    replaced_md.add(replaces)
        except Exception:  # noqa: BLE001
            logger.exception("生成多格式演示课件失败（将退回 markdown）：%s", fname)

    for filename, content in docs.items():
        if filename in replaced_md:
            continue
        path = seed_dir / filename
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        try:
            await ingest_file(
                db, user.id, str(path), filename,
                forced_course_name=_course_for_seed_file(filename),
                forced_doc_type=_doc_type_for_seed_file(filename),
                use_llm=False,
            )
        except Exception:  # noqa: BLE001
            logger.exception("回退 md 资料入库失败: %s", filename)


# ----------------------------- 全学期真实感状态：进行中复习计划 / 历史完成DDL / 真实历史对话 -----------------------------

def _seed_extra_ddls(db: Session, user: User, now: datetime) -> None:
    """写入演示账号的已完成历史 DDL 与 1 条近期逾期补交项（均不触碰 SEED_DDL_SOURCE）。"""
    courses = db.query(Course).filter_by(user_id=user.id).all()
    for src, sample_map, status in (
        (SEED_OVERDUE_SOURCE, DEMO_OVERDUE_SAMPLES, "pending"),
        (SEED_DONE_SOURCE, DEMO_DONE_DDL_SAMPLES, "done"),
    ):
        db.query(DDL).filter_by(user_id=user.id, source=src).delete(synchronize_session=False)
        for title, detail, days, clock, priority, keyword in sample_map.get(user.username, ()):
            r_title, r_detail, course = _resolve_demo_ddl(title, detail, keyword, courses)
            due = (now + timedelta(days=days)).replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
            db.add(DDL(
                user_id=user.id,
                course_id=course.id if course else None,
                title=r_title, detail=r_detail, due_at=due,
                priority=priority, status=status, source=src,
            ))
    db.commit()


def _seed_review_plans(db: Session, user: User, now: datetime) -> None:
    """为演示账号创建进行中的真实复习计划（从已入库课件提取知识树，并模拟前 1–2 天已打卡进度）。"""
    specs = {
        "demo1": [
            (("数据结构",), 9, 3, 2.5),               # 9 天后考，已学完前 3 天（进度约 25%~35%）
            (("操作系统", "计算机网络"), 14, 3, 2.0),  # 14 天后考，优先操作系统，真实资料库下回退到计算机网络
        ],
        "demo2": [
            (("计算机组成原理", "数字逻辑与计算机组成", "C++ 程序设计"), 11, 2, 2.0),
        ],
    }.get(user.username, [])

    today_day = now.date()
    for candidates, days_ahead, done_prefix_days, hours in specs:
        course = None
        for cname in candidates:
            course = db.query(Course).filter_by(user_id=user.id, name=cname).first()
            if course is not None:
                break
        if course is None:
            continue
        # 已有计划不重复建
        if db.query(Exam).filter_by(user_id=user.id, course_id=course.id).first():
            continue
        files = db.query(DocumentFile).filter_by(user_id=user.id, course_id=course.id).order_by(DocumentFile.id).all()
        tree = fallback_tree(files, course.name)
        flat = flatten_points(tree)
        if not flat:
            tree = stub_tree(course.name)
            flat = flatten_points(tree)

        exam_day = today_day + timedelta(days=days_ahead)
        start_day = today_day - timedelta(days=done_prefix_days)
        days_list = schedule_plan(flat, exam_day, start=start_day, hours_per_day=hours)
        exam = Exam(
            user_id=user.id,
            course_id=course.id,
            course_name=course.name,
            exam_date=datetime(exam_day.year, exam_day.month, exam_day.day),
            knowledge_tree=json.dumps(tree, ensure_ascii=False),
        )
        db.add(exam)
        db.flush()
        for offset, items in enumerate(days_list):
            day_d = start_day + timedelta(days=offset)
            db.add(ReviewTask(
                user_id=user.id,
                exam_id=exam.id,
                day=datetime(day_d.year, day_d.month, day_d.day),
                topics=json.dumps(items, ensure_ascii=False),
                done=(day_d < today_day),
                order_index=offset,
            ))
        db.commit()
        reschedule_after_progress(db, exam, hours_per_day=hours)
        sync_exam_ddl(db, user.id, course.id, course.name, exam_day)


def _seed_chat_sessions(db: Session, user: User, now: datetime) -> None:
    """为演示账号预置带真实课件引用溯源卡片的历史对话会话，点击来源即可直达 PDF/Word 预览。"""
    if db.query(ChatSession).filter_by(user_id=user.id).count() > 0:
        return
    files = db.query(DocumentFile).filter_by(user_id=user.id).all()

    def _find_doc(*substrs: str) -> DocumentFile | None:
        for substr in substrs:
            hit = next((f for f in files if substr in (f.filename or "")), None)
            if hit is not None:
                return hit
        return None

    def _find_page(doc: DocumentFile | None, keywords: tuple[str, ...], default_page: int) -> int:
        if doc is None:
            return default_page
        chunks = (db.query(Chunk.page, Chunk.text)
                    .filter_by(user_id=user.id, file_id=doc.id)
                    .order_by(Chunk.chunk_index).all())
        for kw in keywords:
            for page, text in chunks:
                if page and kw in (text or ""):
                    return int(page)
        return default_page

    if user.username == "demo1":
        tree_pdf = _find_doc("树与二叉树", "树和二叉树")
        os_docx = _find_doc("进程管理")
        net_pdf = _find_doc("拥塞控制", "传输层")
        dp_pdf = _find_doc("动态规划")

        # 会话 1：数据结构问答（带真实课件精准跳页引用）
        s1 = ChatSession(user_id=user.id, title="二叉树遍历与哈夫曼树考点梳理",
                         created_at=now - timedelta(hours=18))
        db.add(s1)
        db.flush()
        p_trav = _find_page(tree_pdf, ("先序遍历", "中序遍历", "遍历"), 2) if (tree_pdf and "树与二叉树" not in tree_pdf.filename) else 2
        p_huff = _find_page(tree_pdf, ("哈夫曼", "赫夫曼", "带权路径"), 3) if (tree_pdf and "树与二叉树" not in tree_pdf.filename) else 3
        tree_name = tree_pdf.filename if tree_pdf else "数据结构-第5章-树与二叉树（课件）.pdf"
        src_p2 = [{"index": 1, "file_id": tree_pdf.id, "filename": tree_pdf.filename,
                   "section": "二叉树的遍历与线索化", "page": p_trav}] if tree_pdf else []
        src_p3 = [{"index": 1, "file_id": tree_pdf.id, "filename": tree_pdf.filename,
                   "section": "哈夫曼树与前缀编码", "page": p_huff}] if tree_pdf else []
        db.add_all([
            ChatMessage(
                session_id=s1.id, user_id=user.id, role="user",
                content="二叉树有哪些遍历方式？哪种遍历序列组合能唯一确定一棵二叉树？",
                created_at=now - timedelta(hours=18),
            ),
            ChatMessage(
                session_id=s1.id, user_id=user.id, role="assistant",
                content=(
                    f"根据你上传的《{tree_name}》第 {p_trav} 页整理如下：\n\n"
                    "### 四种基本遍历方式\n"
                    "- **先序遍历（NLR）**：根 → 左子树 → 右子树\n"
                    "- **中序遍历（LNR）**：左子树 → 根 → 右子树\n"
                    "- **后序遍历（LRN）**：左子树 → 右子树 → 根\n"
                    "- **层序遍历**：自上而下、自左而右逐层访问，借助队列实现\n\n"
                    "### 重构唯一性结论（高频考点）\n"
                    "- **中序 + 先序**、**中序 + 后序**、**中序 + 层序** 均可唯一确定一棵二叉树；\n"
                    "- 仅已知 **先序 + 后序** **不能**唯一确定二叉树（无法判断单孩子结点的子树在左还是在右）。"
                ),
                cards=json.dumps([{"type": "sources", "data": {"items": src_p2}}] if src_p2 else [], ensure_ascii=False),
                created_at=now - timedelta(hours=18) + timedelta(seconds=12),
            ),
            ChatMessage(
                session_id=s1.id, user_id=user.id, role="user",
                content="哈夫曼树的带权路径长度 WPL 怎么算？",
                created_at=now - timedelta(hours=17, minutes=50),
            ),
            ChatMessage(
                session_id=s1.id, user_id=user.id, role="assistant",
                content=(
                    f"在课件《{tree_name}》第 {p_huff} 页「哈夫曼树与前缀编码」中定义：\n\n"
                    "- **公式**：`WPL = ∑(w_i × l_i)`，其中 `w_i` 为第 `i` 个叶结点的权值，`l_i` 为根到该叶结点的路径边数。\n"
                    "- **速算技巧**：`WPL` 也等于构造过程中**所有非叶结点（每次合并产生的新根）权值之和**，考试验算非常方便。\n"
                    "- **结点总数**：`n` 个叶结点构造的哈夫曼树共有 `2n - 1` 个结点，且不含度为 1 的结点。"
                ),
                cards=json.dumps([{"type": "sources", "data": {"items": src_p3}}] if src_p3 else [], ensure_ascii=False),
                created_at=now - timedelta(hours=17, minutes=49),
            ),
        ])

        # 会话 2：跨课对比问答（内置示例用 OS+计网；真实资料库用 算法动态规划+计网）
        if os_docx is not None:
            s2 = ChatSession(user_id=user.id, title="进程调度对比与 TCP 拥塞控制",
                             created_at=now - timedelta(hours=4))
            db.add(s2)
            db.flush()
            src_multi = [{"index": 1, "file_id": os_docx.id, "filename": os_docx.filename,
                          "section": "3.4 处理器调度与线程模型", "page": 1}]
            if net_pdf:
                src_multi.append({"index": 2, "file_id": net_pdf.id, "filename": net_pdf.filename,
                                  "section": "4.4 TCP 流量控制与拥塞控制", "page": 3})
            db.add_all([
                ChatMessage(
                    session_id=s2.id, user_id=user.id, role="user",
                    content="帮我对比一下 FCFS、SJF 和时间片轮转 RR 调度，另外顺便复习下 TCP 快重传触发条件。",
                    created_at=now - timedelta(hours=4),
                ),
                ChatMessage(
                    session_id=s2.id, user_id=user.id, role="assistant",
                    content=(
                        "结合你的《操作系统》讲义与《计算机网络》第 4 章课件，要点对照如下：\n\n"
                        "### 1. 进程调度算法对比\n"
                        "| 算法 | 是否抢占 | 是否会饥饿 | 适用场景 |\n"
                        "| --- | --- | --- | --- |\n"
                        "| FCFS 先来先服务 | 非抢占 | 否 | 批处理，但短作业易受长作业护航拖慢 |\n"
                        "| SJF 短作业优先 | 可选 | 是 | 平均等待时间最优，长作业可能饥饿 |\n"
                        "| RR 时间片轮转 | 抢占 | 否 | 分时交互系统，公平响应快 |\n\n"
                        "### 2. TCP 快重传与快恢复（TCP Reno）\n"
                        "- **触发条件**：发送方连续收到 **3 个重复的 ACK**（即一共收到 4 次同一确认号）。\n"
                        "- **响应动作**：不等重传计时器超时立即重传缺失报文段；执行快恢复，把 `ssthresh` 设为当前 `cwnd / 2`，`cwnd` 降到新的 `ssthresh` 后进入拥塞避免线性增长。"
                    ),
                    cards=json.dumps([{"type": "sources", "data": {"items": src_multi}}] if src_multi else [], ensure_ascii=False),
                    created_at=now - timedelta(hours=4) + timedelta(seconds=10),
                ),
            ])
        else:
            s2 = ChatSession(user_id=user.id, title="动态规划核心性质与 TCP 拥塞控制",
                             created_at=now - timedelta(hours=4))
            db.add(s2)
            db.flush()
            src_multi = []
            if dp_pdf:
                p_dp = _find_page(dp_pdf, ("最优子结构", "重叠子问题", "动态规划"), 2)
                src_multi.append({"index": 1, "file_id": dp_pdf.id, "filename": dp_pdf.filename,
                                  "section": "动态规划基本要素", "page": p_dp})
            if net_pdf:
                p_net = _find_page(net_pdf, ("拥塞控制", "快重传", "慢启动"), 3)
                src_multi.append({"index": len(src_multi) + 1, "file_id": net_pdf.id, "filename": net_pdf.filename,
                                  "section": "TCP 拥塞控制与可靠传输", "page": p_net})
            db.add_all([
                ChatMessage(
                    session_id=s2.id, user_id=user.id, role="user",
                    content="帮我总结一下动态规划适用的基本要素，另外顺便复习下 TCP 拥塞控制和快重传触发条件。",
                    created_at=now - timedelta(hours=4),
                ),
                ChatMessage(
                    session_id=s2.id, user_id=user.id, role="assistant",
                    content=(
                        "结合你的《算法设计与分析》动态规划课件与《计算机网络》传输层课件，要点对照如下：\n\n"
                        "### 1. 动态规划适用要素\n"
                        "- **最优子结构**：原问题的最优解包含其子问题的最优解。\n"
                        "- **重叠子问题**：递归分解时会反复遇到相同子问题，适合自底向上填表或记忆化消除冗余计算。\n"
                        "- **无后效性**：当前阶段状态确定后，后续决策仅依赖当前状态，与之前路径无关。\n\n"
                        "### 2. TCP 拥塞控制与快重传（TCP Reno）\n"
                        "- **慢启动与拥塞避免**：`cwnd < ssthresh` 时每 RTT 指数翻倍，达到门限后每 RTT 线性加 1（AIMD）。\n"
                        "- **快重传触发条件**：发送方连续收到 **3 个冗余 ACK** 时不等超时立即重传缺失报文段；快恢复把 `ssthresh` 设为当前 `cwnd / 2` 后进入拥塞避免。"
                    ),
                    cards=json.dumps([{"type": "sources", "data": {"items": src_multi}}] if src_multi else [], ensure_ascii=False),
                    created_at=now - timedelta(hours=4) + timedelta(seconds=10),
                ),
            ])
        db.commit()
    elif user.username == "demo2":
        cache_pdf = _find_doc("存储系统")
        if cache_pdf is not None:
            s1 = ChatSession(user_id=user.id, title="Cache 三种地址映射方式对比",
                             created_at=now - timedelta(hours=6))
            db.add(s1)
            db.flush()
            src = [{"index": 1, "file_id": cache_pdf.id, "filename": cache_pdf.filename,
                    "section": "4.3 Cache 三种地址映射与替换写策略", "page": 2}]
            db.add_all([
                ChatMessage(
                    session_id=s1.id, user_id=user.id, role="user",
                    content="Cache 的直接映射、全相联和组相联有什么区别？",
                    created_at=now - timedelta(hours=6),
                ),
                ChatMessage(
                    session_id=s1.id, user_id=user.id, role="assistant",
                    content=(
                        "根据《计算机组成原理-第4章-存储系统（课件）.pdf》第 2 页：\n\n"
                        "- **直接映射**：主存块只能放到 `主存块号 mod Cache行数` 唯一位置，硬件最简单但冲突率高。\n"
                        "- **全相联映射**：主存块可放入任意行，冲突率最低，但需并行比较所有标记位，成本高。\n"
                        "- **组相联映射**：将 Cache 分组，组间直接映射、组内全相联（常见 2 路 / 4 路 / 8 路），在命中率与硬件复杂度间取得最佳折中。"
                    ),
                    cards=json.dumps([{"type": "sources", "data": {"items": src}}], ensure_ascii=False),
                    created_at=now - timedelta(hours=6) + timedelta(seconds=9),
                ),
            ])
        else:
            logic_doc = _find_doc("时序逻辑元件", "逻辑函数优化", "计算机逻辑基础")
            p_logic = _find_page(logic_doc, ("触发器", "时序", "卡诺图"), 2)
            s1 = ChatSession(user_id=user.id, title="组合逻辑与时序逻辑电路核心区别",
                             created_at=now - timedelta(hours=6))
            db.add(s1)
            db.flush()
            src = [{"index": 1, "file_id": logic_doc.id, "filename": logic_doc.filename,
                    "section": "时序逻辑元件与状态转换", "page": p_logic}] if logic_doc else []
            doc_label = f"《{logic_doc.filename}》" if logic_doc else "《数字逻辑与计算机组成》课件"
            db.add_all([
                ChatMessage(
                    session_id=s1.id, user_id=user.id, role="user",
                    content="组合逻辑电路和时序逻辑电路在结构和输出特性上有什么本质区别？",
                    created_at=now - timedelta(hours=6),
                ),
                ChatMessage(
                    session_id=s1.id, user_id=user.id, role="assistant",
                    content=(
                        f"根据你的课件{doc_label}第 {p_logic} 页整理如下：\n\n"
                        "- **组合逻辑电路**：无记忆元件、无反馈回路，任意时刻输出仅取决于**当前输入**（常用卡诺图化简最小项）。\n"
                        "- **时序逻辑电路**：由组合逻辑与**存储元件（锁存器/触发器）**组成，输出不仅取决于当前输入，还取决于电路的**历史状态**。\n"
                        "- **两类经典模型**：Mealy 型输出与当前输入和现态都有关；Moore 型输出仅与现态有关。"
                    ),
                    cards=json.dumps([{"type": "sources", "data": {"items": src}}] if src else [], ensure_ascii=False),
                    created_at=now - timedelta(hours=6) + timedelta(seconds=9),
                ),
            ])
        db.commit()


async def _seed_demo_rich_state(db: Session, user: User) -> None:
    """为指定演示账号初始化完整学期状态：示例待办 DDL、已完成/逾期 DDL、进行中复习计划与历史对话。"""
    now = datetime.now()
    refresh_demo_ddls(db, now=now, usernames={user.username})
    _seed_extra_ddls(db, user, now)
    _seed_review_plans(db, user, now)
    _seed_chat_sessions(db, user, now)


async def reset_demo_account(db: Session, user: User, data_dir: str | None = None) -> dict:
    """将指定演示账号（demo1 / demo2 / demo3）彻底清空并恢复为初始全学期演示数据。"""
    if user.username not in DEMO_USERNAMES:
        raise ValueError("仅演示账号支持恢复初始数据")
    base_dir = Path(data_dir or settings.data_dir)

    # 1) 清理向量与业务数据表（保留账号登录凭据，昵称还原默认）
    file_rows = db.query(DocumentFile.id, DocumentFile.stored_path).filter_by(user_id=user.id).all()
    for fid, _ in file_rows:
        vector_store.remove_file(user.id, fid)
    for model in (Chunk, Notification, ReviewTask, Exam, DDL, ChatMessage, ChatSession, DocumentFile, Course):
        db.query(model).filter(model.user_id == user.id).delete(synchronize_session=False)
    acc = next((a for a in TEST_ACCOUNTS if a["username"] == user.username), None)
    if acc:
        user.nickname = acc["nickname"]
    db.commit()

    # 2) 清理磁盘上该用户的上传与旧种子目录
    shutil.rmtree(base_dir / "uploads" / str(user.id), ignore_errors=True)
    shutil.rmtree(base_dir / "uploads" / user.username, ignore_errors=True)
    shutil.rmtree(base_dir / "seed_files" / user.username, ignore_errors=True)

    # 3) 重新灌入资料与全学期状态
    scope = acc["seed_scope"] if acc else ""
    if scope:
        catalog = _load_catalog(base_dir)
        materials_dir = _find_materials_dir()
        if catalog is not None:
            await _ingest_from_catalog(db, user, catalog, scope=scope,
                                       scope_prefix=user.username, data_dir=base_dir, max_per_user=None)
        else:
            folder_set = DEMO1_FOLDERS if scope == "demo1" else DEMO2_FOLDERS if scope == "demo2" else set()
            if materials_dir is not None and folder_set:
                await _ingest_folder(db, user, materials_dir, folder_set,
                                     scope_prefix=user.username, data_dir=base_dir, max_per_user=120)
            else:
                md_map = DOC_MAIN if scope == "demo1" else DOC_COCO if scope == "demo2" else {}
                if md_map:
                    await _seed_fallback_md(db, user, md_map, scope_prefix=user.username, data_dir=base_dir)
        await _seed_demo_rich_state(db, user)

    return {
        "username": user.username,
        "courses": db.query(Course).filter_by(user_id=user.id).count(),
        "files": db.query(DocumentFile).filter_by(user_id=user.id).count(),
        "ddls": db.query(DDL).filter_by(user_id=user.id).count(),
        "exams": db.query(Exam).filter_by(user_id=user.id).count(),
        "sessions": db.query(ChatSession).filter_by(user_id=user.id).count(),
    }


async def seed_if_empty(db: Session, data_dir: str | None = None) -> None:
    if not settings.seed_demo:
        logger.info("SEED_DEMO 已关闭：不创建演示账号，也不刷新示例 DDL")
        return
    if db.query(User).filter_by(username="demo1").first():
        refresh_demo_ddls(db)
        return
    data_dir = data_dir or settings.data_dir
    materials_dir = _find_materials_dir()
    catalog = _load_catalog(data_dir)

    logger.info("初始化预置演示账号与全学期演示数据 …")
    for acc in TEST_ACCOUNTS:
        user = User(username=acc["username"],
                    password_hash=hash_password(acc["password"]),
                    nickname=acc["nickname"],
                    email=acc["email"])
        db.add(user)
        db.commit()

        scope = acc["seed_scope"]
        if not scope:
            continue

        if catalog is not None:
            await _ingest_from_catalog(db, user, catalog, scope=scope,
                                       scope_prefix=acc["username"],
                                       data_dir=Path(data_dir), max_per_user=None)
        else:
            folder_set = DEMO1_FOLDERS if scope == "demo1" else DEMO2_FOLDERS if scope == "demo2" else set()
            if materials_dir is not None and folder_set:
                await _ingest_folder(db, user, materials_dir, folder_set,
                                     scope_prefix=acc["username"],
                                     data_dir=Path(data_dir), max_per_user=120)
            else:
                md_map = DOC_MAIN if scope == "demo1" else DOC_COCO if scope == "demo2" else {}
                if md_map:
                    await _seed_fallback_md(db, user, md_map, scope_prefix=acc["username"],
                                            data_dir=data_dir)
        await _seed_demo_rich_state(db, user)

    logger.info("全学期演示数据初始化完成：demo1 / demo2 / demo3")


def run_seed(session_factory, data_dir: str | None = None) -> None:
    db = session_factory()
    try:
        asyncio.run(seed_if_empty(db, data_dir))
    finally:
        db.close()
