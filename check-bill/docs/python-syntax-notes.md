# Python 语法速查笔记(学习积累·详细版)

> 记录学习本项目过程中遇到的 Python 语法点。
> 每条按固定结构展开: **原代码 → 逐段标注 → 执行过程逐步推演 → 等价写法 → Java 对照 → 易错点**。
> 有新疑问随时补充进对应章节。

---

## 1. 生成器与 yield(loader.py `_iter_detail_rows`)

### 原代码

```python
def _iter_detail_rows(detail_path: Path) -> Iterator[dict[str, object]]:
    with detail_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        ...
        for lineno, parts in enumerate(reader, start=2):
            ...
            yield {                       # ← 关键字
                "channel_order_no": parts[0],
                "amount": Decimal(parts[1]),
                ...
            }
```

### yield 是什么

`yield` 不是变量, 是**函数身份的开关**: 函数体里只要出现一个 `yield`, 这个函数就从普通函数变成**生成器函数**。

### 两种函数的执行方式对比

**普通函数(return)**:

```
调用 → 从头跑到尾 → return 一次性交出全部结果 → 函数结束
```

**生成器函数(yield)**:

```
第 1 次取值: 从第一行跑到第 1 个 yield → 交出值 → 【冻结在这行】
第 2 次取值: 从冻结处恢复 → 跑到下一个 yield → 交出值 → 【再冻结】
...
取值端停止(for 结束/文件读完): 函数自然结束
```

### 逐步推演(以 3 行 CSV 为例)

```
调用 _iter_detail_rows(path) → 【什么都不执行!】只返回一个"生成器对象"
                              (类比: 拿到一张提货单, 货还没动)

for r in 生成器:              ← 第 1 次取值
    打开文件, 读表头, 解析第 2 行
    碰到 yield {...}          → r = 第 1 行的 dict
                              → 生成器冻结在 yield 这行

for 转第 2 圈                 ← 第 2 次取值
    从 yield 处恢复, for 循环走到下一行, 解析第 3 行
    碰到 yield {...}          → r = 第 2 行的 dict, 再冻结

...文件读完, for 循环自然走完 → 生成器函数结束, 不再有值
```

### 内存对比(为什么用 yield 不用 return list)

| | `return [dict, dict, ...]` | `yield dict` 逐条 |
|---|---|---|
| 100 万行内存 | 约 1~2GB(全量 dict 列表) | **几 MB**(任何时刻只有一行) |
| 首行可用时间 | 全部解析完才返回 | 立刻 |
| 千万行文件 | OOM | 正常跑 |

### 本项目的特殊用法: 同一文件迭代两遍

```python
for r in _iter_detail_rows(detail_path):   # 第一遍: 校验+统计(不碰数据库)
for r in _iter_detail_rows(detail_path):   # 第二遍: 分批入库
```

注意: 两次是**各自新建的生成器**(调用一次返回一个新对象), 都从头解析一遍。文件是同一份、解析是纯函数, 两遍结果必然一致。换来的好处: 校验失败时数据库干干净净, 一个字都没入库。

### Java 对照

Java 17 没有直接等价物; 最接近的是 `Stream` 的惰性求值:

```java
// Java: Stream 也是"终端操作才触发计算", 但写法完全不同
Stream<Row> rows = Files.lines(path).map(this::parse);   // 类似生成器
```

Python 的 yield 是语言级支持, 任何函数加 yield 即可, 不需要 Stream API。

---

## 2. iter(函数, 哨兵) 双参数形式(loader.py 分块 MD5)

### 原代码

```python
digest = hashlib.md5()
with detail_path.open("rb") as f:
    for chunk in iter(lambda: f.read(_MD5_CHUNK), b""):
        digest.update(chunk)
```

### 逐段标注

```python
iter( lambda: f.read(_MD5_CHUNK) , b"" )
│    │                           │   └── ② 哨兵值(sentinel): 返回值等于它就停
│    │                           └── ① 无参函数: 每次调用读 1MB(1<<20 字节)
│    └── iter 的双参数用法: 反复调用①, 逐个产出返回值, 直到等于②
└── 内置函数 iter 的第二种形态(平时常见的 iter(列表) 是第一种)
```

**为什么用 lambda**: `iter` 需要的是"**可以被反复调用的函数**", 而不是"一次调用的结果"。
`f.read(1MB)` 直接写 = 只调用一次; `lambda: f.read(1MB)` = 把"读一次"这个动作打包成函数交给 iter 反复执行。

### 执行过程推演(文件 2.5MB)

```
iter 内部循环:
  调用 lambda → f.read(1MB) → 第 1 块(1MB)   ≠ b"" → 产出给 for
  调用 lambda → f.read(1MB) → 第 2 块(1MB)   ≠ b"" → 产出给 for
  调用 lambda → f.read(1MB) → 第 3 块(0.5MB) ≠ b"" → 产出给 for
  调用 lambda → f.read(1MB) → b""(读完了)    == b"" → 停止, for 结束

每产出一块: digest.update(chunk) 把这块字节喂给 MD5 计算器
```

### 关键性质: MD5 分段算 == 一次算

MD5 算法天然支持分块喂数据(`update` 累积内部状态), 最终 `hexdigest()` 与把整个文件一次性 `hashlib.md5(all_bytes)` 的结果**完全相同**。区别只在内存: 分块恒定 1MB, 全量=文件大小。

### 等价普通写法

```python
while True:
    chunk = f.read(_MD5_CHUNK)
    if chunk == b"":
        break
    digest.update(chunk)
```

`iter(函数, 哨兵)` 就是把这三行压成 for 的一行。

---

## 3. Decimal 精度与舍入(matcher.py / profit.py)

### 原代码

```python
expected = (abs(biz.amount) * (s2.merchant_fee_rate - s2.channel_cost_rate)).quantize(
    Decimal("0.01"), rounding=ROUND_DOWN
)
```

### 逐段标注

```python
( abs(biz.amount) * (merchant_fee_rate - channel_cost_rate) )
  │              │   └── ③ 费率差: 商户费率 − 通道成本 = 净利差率
  │              └── ② Decimal 相乘: 精确, 但小数位会变长
  └── ① 取绝对值: 退款单金额是负数, 分润按正向算
.quantize( Decimal("0.01") , rounding=ROUND_DOWN )
│          │                 └── ⑤ 舍入方向: 直接舍去(不进位)
│          └── ④ 精度模板: 不是数值! 含义是"对齐到两位小数"
└── quantize: 把任意精度的小数定格到模板位数
```

### 为什么必须 quantize

乘法会产生长尾巴:

```
300.33 × 0.0018 = 0.540594   ← 6 位小数, "钱"没法入账
0.540594.quantize(Decimal("0.01")) → 0.54   ← 定格到分
```

`Decimal("0.01")` 作为模板时**只看它有几位小数**, 不看值是多少:

```python
Decimal("1.2345").quantize(Decimal("0.01"))   # → 1.23
Decimal("100").quantize(Decimal("0.01"))      # → 100.00 (整数也补齐两位)
```

### 八种舍入方向(重点)

| 常量 | 行为 | 1.235→ | -1.235→ | 金融用途 |
|---|---|---|---|---|
| `ROUND_HALF_UP`(默认) | 四舍五入 | 1.24 | -1.24 | 计息(给客户) |
| `ROUND_DOWN` | 朝零舍去 | 1.23 | -1.23 | **分润/付钱**(宁少勿多) |
| `ROUND_UP` | 朝远零进位 | 1.24 | -1.24 | 扣手续费(收钱保守) |
| `ROUND_FLOOR` | 朝负无穷 | 1.23 | -1.24 | 与 DOWN 只在负数时不同! |
| `ROUND_HALF_EVEN` | 一半靠偶数 | 1.24 | -1.24 | 统计(1.245→1.24) |

**行业铁律**: 分润舍去(少可补, 多是资损)、收费向上、计息四舍五入。有退款负金额时, DOWN 和 FLOOR 会差一分钱, 选错就是账务事故。

### 其他成员速查

```python
Decimal("12.75").to_integral_value(rounding=ROUND_DOWN)  # → 12 (取整)
Decimal("1.50").normalize()                              # → 1.5 (去尾零; 100→1E+2 慎用)
Decimal("1.234").scaleb(2)                               # → 123.4 (×10²)
Decimal("100").fma(Decimal("0.0018"), Decimal("5"))      # → 5.18 (乘加一步, 精度更高)
getcontext().prec                                        # 全局 28 位有效数字(大数连乘静默截断!)
```

### Java 对照

```java
x.multiply(rate).setScale(2, RoundingMode.DOWN)   // ≈ quantize(Decimal("0.01"), ROUND_DOWN)
```

---

## 4. 字典推导式(matcher.py 建索引)

### 原代码

```python
internal_by_chn = {r.channel_order_no: r for r in internal_rows if r.channel_order_no}
```

### 逐段标注

```python
{ r.channel_order_no : r   for r in internal_rows   if r.channel_order_no }
  └──① 键表达式        └──② 值表达式    └──③ 遍历源        └──④ 过滤条件(可选)
```

- ①②: 键=通道流水号(字符串), 值=整条流水对象
- ③: 遍历内部流水列表
- ④: 只收"流水号非空"的记录(空值没有配对键, 且多条空键会互相覆盖)

### 等价普通写法

```python
internal_by_chn = {}
for r in internal_rows:
    if r.channel_order_no:
        internal_by_chn[r.channel_order_no] = r
```

### 为什么要转字典: 复杂度

| 查找方式 | 每笔耗时(n=10 万) | 整体 |
|---|---|---|
| 列表线性找 `next(r for r in rows if r.channel_order_no==x)` | 平均 5 万次比较 | O(n²), 亿级比较 |
| 字典 `d.get(x)` | 1 次 | O(n) |

对账是"每笔内部流水都要去通道侧问一次", 字典索引把分钟级降到毫秒级——**空间换时间**。

### 细节

- 字典键唯一, 重复插入**后值覆盖前值**
- `if r.channel_order_no`: Python 里非空字符串为真, `None`/`""` 为假, 一个条件同时防两种

### Java 对照

```java
Map<String, BizTransactionLog> m = new HashMap<>();
for (var r : internalRows) {
    if (r.getChannelOrderNo() != null && !r.getChannelOrderNo().isEmpty()) {
        m.put(r.getChannelOrderNo(), r);
    }
}
// Java 没有推导式, 只能循环 put
```

---

## 5. 元组解包 / .items() / 丢弃变量 _(matcher.py 循环)

### 原代码 1

```python
for chn_no, biz in internal_by_chn.items():
    bill = channel_by_chn.get(chn_no)
```

### 逐段标注

```python
for  chn_no ,  biz   in  internal_by_chn.items():
     │        │            │
     │        │            └── .items() 把字典每个键值对包成 (key, value) 元组逐个交出
     │        └── value 接住"第 1 个位置" → 流水对象
     └── key 接住"第 0 个位置" → 通道流水号 "CHK_99901"
```

**解包只认位置, 不认名字**——`chn_no` 之所以是通道流水号, 是因为建字典时键就是它;
名字起错了不会报错(所以之前把 `order_no` 改名 `chn_no`)。

### 原代码 2(sum 里的解包)

```python
sum((p for _, p in chain_profits), Decimal("0"))
```

```python
chain_profits = [(<AgentAccount SERV_888>, Decimal("0.15")),
                 (<AgentAccount AGT1_666>, Decimal("0.15"))]
#                  ↑第0个位置            ↑第1个位置

for _, p in chain_profits:
#   │   └── p 接住第 1 个位置(金额) —— 名字叫什么都行, 位置决定一切
#   └── _ = 丢弃变量的惯例名: "第 0 个位置(代理对象)我用不到"
```

### `_` 的三种常见用法

```python
for _ in range(3): ...        # ① 循环 3 次, 不关心第几次
_, p = (agent, 0.15)          # ② 元组解包占位丢弃
x, _ = func_returns_two()     # ③ 只要第二个返回值
```

### "p 怎么知道是金额"——位置契约

解包本身**不做任何语义检查**, 保证"第 1 个位置是金额"的是上游契约:

```python
def compute_profit_chain(...) -> list[tuple[AgentAccount, Decimal]]:
#                                                  └── 契约写在返回类型注解里
```

如果有人把返回顺序调换, 解包不报错、错流到下游——防线是**契约测试**(断言金额 0.30 的测试立刻红)。动态类型项目里, 测试就是编译器。

### Java 对照

```java
for (var entry : map.entrySet()) {
    var key = entry.getKey();       // ≈ chn_no
    var val = entry.getValue();     // ≈ biz
}
// Python 把 getKey/getValue 两步压成一行解包
```

---

## 6. sum(生成器, 起始值)(matcher.py 应补总额)

### 原代码

```python
due = sum((p for _, p in chain_profits), Decimal("0"))
```

### 逐段标注(每个字符都有含义)

```python
due = sum( (p for _, p in chain_profits) , Decimal("0") )
      │   │                       │        │
      │   │                       │        └── ③ 起始值: 从 Decimal("0") 开始累加
      │   │                       │            【必须显式给!】
      │   └── ② 生成器表达式: "逐个产出 p" 的惰性序列
      │       └── for _, p in chain_profits: 遍历元组列表并解包(见第 5 节)
      │           ├── p  = 每级的应得金额(要的)
      │           └── _  = 代理对象(不要, 丢弃)
      └── ① 内置函数 sum: 把序列逐项加起来
```

### 三个参数逐个讲

**① `sum`**: 内置函数。只传一个参数时: `sum([1,2,3])` → 6, 但起始值默认是**整数 0**。

**② 生成器表达式 `(p for _, p in chain_profits)`**:

- 语法 = 把列表推导式 `[p for _, p in chain_profits]` 的方括号换成圆括号
- 列表推导式: **立刻**算出所有元素, 造一个完整列表 `[0.15, 0.15]`
- 生成器表达式: **不造列表**, 被 sum 消费时才逐个吐出 `0.15`、`0.15`
- 数据量大时生成器版省一次中间列表的内存

**③ `Decimal("0")` 起始值——为什么必须写**:

```python
sum([...], Decimal("0"))    # 0 + 0.15 + 0.15 = Decimal("0.30") ✓ 全程 Decimal
sum([...])                  # 默认从 int 0 开始: 0 + Decimal 也能算, 但...
                            # 账务约定: 金额运算全程 Decimal, 不与 int/float 混算
                            # 显式写出来是给读代码的人看的"口径声明"
```

### 执行过程逐步推演

```
chain_profits = [(SERV对象, 0.15), (AGT1对象, 0.15)]

sum 内部:
  acc = Decimal("0")            ← 起始值
  生成器吐第 1 个值: p=0.15     → acc = 0 + 0.15 = 0.15
  生成器吐第 2 个值: p=0.15     → acc = 0.15 + 0.15 = 0.30
  生成器耗尽                    → 返回 Decimal("0.30")

due = 0.30   ← 代理链应补总额(不含平台留存 0.24, 那部分在平台手里不用补)
```

### 同款写法在项目里的其他出现

```python
# matcher.py:171  内部侧应结净额
stats.internal_net = sum((r.amount - r.fee for r in internal_rows), Decimal("0"))
#                       └── 每项不是取字段, 而是现算一个表达式(金额−手续费)
```

### 等价写法(全部等价, 按显式程度排序)

```python
# ① 普通循环(最直白)
due = Decimal("0")
for _, profit in chain_profits:
    due += profit

# ② 列表推导式版 sum(多花一份中间列表内存)
due = sum([p for _, p in chain_profits], Decimal("0"))

# ③ 原写法: 生成器版(无中间列表, 最省内存)
due = sum((p for _, p in chain_profits), Decimal("0"))
```

### Java 对照

```java
BigDecimal due = chainProfits.stream()
        .map(Pair::getValue)                    // ≈ "for _, p" 只要金额丢对象
        .reduce(BigDecimal.ZERO, BigDecimal::add);  // ≈ sum(..., Decimal("0"))
// ZERO 起始 + 逐项相加, 与 Python 的 sum(生成器, 起始值) 一一对应
```

### 易错点

```python
sum([], Decimal("0"))    # 空列表 → 返回起始值 Decimal("0"), 不报错 ✓
sum([])                  # 空列表 → 返回 int 0, 类型和预期不符(账务代码要防)
sum((p for _, p in x))   # 忘了起始值: 0 + Decimal 虽然能算, 但违反口径约定
```

---

## 7. @dataclass 与 field(default_factory)(matcher.py)

### 原代码

```python
@dataclass
class ReconStats:
    internal_count: int = 0
    ...
    candidates: list[DiffCandidate] = field(default_factory=list)

    @property
    def pool_count(self) -> int:
        return len(self.candidates)
```

### @dataclass 干了什么

只声明字段和类型, 装饰器自动生成三个方法:

```python
__init__   # ReconStats() 一行创建, 所有字段取默认值
__repr__   # 打印显示全部字段值(调试友好)
__eq__     # 两个实例按字段值比较
```

没有它, 要手写一长串 `def __init__(self): self.x = 0 ...`。

### 可变默认值陷阱(必须用 default_factory 的原因)

```python
candidates: list = []                        # ❌ 错误!
# Python 默认值在"函数/类定义时"创建一次, 所有实例共享同一个列表
# → 第一批对账的差错单会串进第二批的 stats 里(跨批次污染 bug)

candidates: list = field(default_factory=list)   # ✓ 每次实例化现场 new 一个新列表
```

### 字段顺序规则(之前踩过的坑)

```python
amount: Decimal
trade_time: datetime | None = None   # 有默认值
description: str                     # 无默认值 → TypeError: 报错!
# 规则: 无默认值的字段必须排在有默认值的字段之前
```

### @property(派生值)

```python
@property
def pool_count(self) -> int:
    return len(self.candidates)
```

- 外部写 `stats.pool_count`(**不带括号**), 实际执行方法体
- 用途: 派生值不落字段——存一个 `pool_count` 字段还得记得与 `candidates` 同步, 现算永远正确

### Java 对照

```java
// Java 16+ record 与 dataclass 最接近
record ReconStats(int internalCount, List<DiffCandidate> candidates) {}
// 自动生成构造器/toString/equals; 但 record 字段不可变, dataclass 可变
```

---

## 8. Path 与文件打开参数(loader.py)

### 原代码两处对比

```python
with detail_path.open("rb") as f:                          # MD5 用
with detail_path.open("r", encoding="utf-8", newline="") as f:   # 解析用
```

### 逐参数标注

```python
.open( "rb" )
       ││
       │└── b = binary 二进制: 读到的是 bytes, MD5 算原始字节指纹必须用它
       └─── r = read 文本模式: 读到的是 str, 按行解析用它

.open( "r", encoding="utf-8", newline="" )
       │    │                └── ③ 不做换行符翻译 —— csv 模块官方要求:
       │    │                    防止引号包裹的多行字段被错误拆行
       │    └── ② 显式 UTF-8 解码: 不写则用系统默认
       │           (Windows 默认 GBK → 中文乱码或 UnicodeDecodeError)
       └── ① 文本只读
```

### `detail_path.open(...)` vs `open(detail_path, ...)`

完全等价——`Path` 对象自带 `.open()` 方法, 内部转手调用内置 `open()`。项目统一用 `path.open()` 是面向对象风格(路径对象上 `.exists()/.glob()/.open()` 一气呵成)。

### 大文件两种读法

```python
f.read_bytes()          # 全量进内存(小文件 OK; 1GB 文件占 1GB 内存)
for chunk in iter(lambda: f.read(1<<20), b""): ...   # 分块流式, 内存恒定(见第 2 节)
```

---

## 9. 条件表达式三元(profit.py 链末费率)

### 原代码

```python
next_rate = chain[i + 1].cost_rate if i + 1 < len(chain) else s.merchant_fee_rate
```

### 逐段标注

```python
next_rate =  A   if  条件  else  B
             │      │           │
             │      │           └── 条件为假时取: 商户费率(没有下级了, 下家就是商户)
             │      └── i+1 < len(chain): 还有下一级吗?
             └── 条件为真时取: 下一级的成本费率(= 我卖给下级的价)
```

Java: `i + 1 < chain.size() ? chain.get(i+1).getCostRate() : settings.getMerchantFeeRate()`。

### 业务含义

链上每级的收入 = (卖给下家的价 − 进价) × 金额。链末级没有"下级代理", 它的**下家就是商户**, 所以按商户费率卖——链条数学闭合:

```
SERV(0.28%) 卖给 AGT1(0.33%) → 赚 0.05%
AGT1(0.33%) 卖给 商户(0.38%) → 赚 0.05%   ← else 分支在此生效
```

---

## 10. SQLAlchemy 查询收尾(matcher.py .first())

### 原代码

```python
hit = session.execute(
    select(ChannelBillRaw).where(
        ChannelBillRaw.channel_code == channel_code,
        ChannelBillRaw.channel_order_no == biz.channel_order_no,
        ChannelBillRaw.settle_date == next_day,
    )
).first()
```

### 逐段标注

```python
select(ChannelBillRaw)                    # ① SELECT * FROM channel_bill_raw
    .where(条件1, 条件2, 条件3)            # ② 多个条件 = AND 连接
session.execute(...)                      # ③ 执行 SQL, 返回 Result(行元组集)
    .first()                              # ④ 只取第一条, SQL 层带 LIMIT 1; 无结果返回 None
```

### 三种收尾方法对比(必背)

| 方法 | 返回 | 空结果 | 多行时 |
|---|---|---|---|
| `.all()` | 列表(每行经 `.scalars()` 后为 ORM 对象) | `[]` | 全给 |
| `.first()` | 单个对象 | `None` | 只给第一条 |
| `.scalar_one()` | 单个对象 | **抛异常** | 多条也**抛异常** |

- `.scalars()`: 把每行的第一个元素(ORM 对象)从行元组里抽出来, 常与 `.all()` 连用
- 选择: 只要"有没有"→ `.first()`; 断言恰好一条(查不到就是 bug)→ `.scalar_one()`
- 唯一约束(`uk_channel_order`)保证该查询至多一条 → `.first()` 不会漏数据

### 判空写法

```python
if hit is not None:      # ✓ Python 判 None 用 is(身份比较)
if hit == None:          # ✗ 不规范(且对重载了 == 的对象可能出错)
if not hit:              # △ 对 ORM 对象有风险, 判 None 一律 is None
```

### Java 对照

```java
Optional<ChannelBillRaw> hit = repo.findByChannelAndOrderAndDate(...);
if (hit.isPresent()) { ... }   // ≈ if hit is not None
```

---

## 11. with 上下文管理器

### 项目里的两种用法

```python
with detail_path.open("r", ...) as f:      # 文件: 退出块时必然 close()
with get_session() as session:             # 会话: 退出块时 commit/rollback + close()
```

### 语义

进入 `with` 块 → 调用对象的 `__enter__`; **无论正常结束还是抛异常**, 离开块时必然调用 `__exit__` 做清理。保证资源不泄漏, 等价 Java 的 try-with-resources:

```java
try (var f = Files.newBufferedReader(path)) { ... }   // Java
with open(path) as f: ...                              # Python(短得多)
```

### 对账代码里的意义

`with get_session() as session:` 里任何一步抛错(校验失败/DB 异常), 会话关闭时自动回滚——不会留半截数据。这就是"先删后插"敢写单事务的底气。

---

## 12. 字典解包合并 **r(loader.py)

### 原代码

```python
buffer.append({"channel_code": channel_code, "settle_date": settle_date, **r})
```

### 逐段标注

```python
{ "channel_code": ..., "settle_date": ..., ** r }
  └── 两个显式键值对              └── ** = 把 r 的所有键值对展开并入
```

### 执行效果

```python
r = {"channel_order_no": "CHK_1", "amount": Decimal("500"), ...}   # CSV 行只有 6 个字段
结果 = {"channel_code": "BANK_A", "settle_date": date(...),        # 补上 2 个上下文字段
        "channel_order_no": "CHK_1", "amount": ...}                # + r 的全部字段
```

**为什么补**: CSV 行里没有"来自哪个通道、哪个清算日"——这两项从**文件名**解析出来, 入库时补到每行上。同名键时后写的覆盖先写的(这里无冲突)。

### Java 对照

```java
Map<String, Object> merged = new HashMap<>();
merged.put("channel_code", ...); merged.put("settle_date", ...);
merged.putAll(r);    // ≈ **r
```

---

## 13. f-string 嵌入表达式

### 项目实例

```python
f"服务商留存 {serv - agt} / 二级代理 {agt}"
f"{agent.agent_no}(层级{a.agent_level}, 成本费率 {a.cost_rate}) 应得 {p}"
```

`{}` 里可以放**任意 Python 表达式**(变量/算式/方法调用), 运行时求值转成字符串拼进去。Java 的 `String.format("%s", ...)` / 文本块替代物, 项目日志与差错描述统一用它。

格式化变体: `f"{amt:.2f}"` 两位小数, `f"{v:>10}"` 右对齐宽度 10。

---

## 14. 常量别名与防腐层(matcher.py LEVEL_*)

### 原代码

```python
LEVEL_LOW = RISK_LOW          # 1
LEVEL_MEDIUM = RISK_MEDIUM    # 3
LEVEL_HIGH = RISK_HIGH        # 5
```

同一个数字 3, 两个语境两个词:

- `RISK_MEDIUM`: **码表视角**("风险等级=中", dicts.py 的公共词汇)
- `LEVEL_MEDIUM`: **引擎视角**("差错处置档位=中", 决定能不能自动处理)

别名的作用 = **防腐层**: 码表将来改名/改值, 只改 matcher 顶部一行; 引擎代码始终说自己的领域语言。铁律: **编码不许裸写数字**, 一律走常量(`TXN_SUCCESS` 而非 `1`)。

---

## 15. lint 相关注释

```python
# noqa: E402                      # 抑制 E402"import 不在文件顶部"(脚本先改 sys.path 再 import 的场景)
from typing import cast
amount_sum += cast(Decimal, r["amount"])   # 类型收窄: 告诉检查器"我保证它是 Decimal"
# type: ignore[operator]          # 粗暴版收窄(整行忽略), cast 更可靠
```

**红线报错先分两类**: 真代码问题(死导入/类型错, 必须修) vs IDE 环境噪音(basedpyright 没识别 .venv, 报"无法解析 sqlalchemy"——用项目根 `pyrightconfig.json` 指定 `venv` 解决, 重启 IDE 生效)。

---

## 16. enumerate(源, 起始编号)

### 项目实例(loader.py / csv 解析)

```python
for lineno, parts in enumerate(reader, start=2):
```

```python
enumerate( reader , start=2 )
           │         └── 编号从 2 开始(文件第 1 行是表头, 数据从第 2 行数起)
           └── 把可迭代对象包成 (序号, 元素) 逐对产出
```

效果: `lineno` = CSV 的真实行号(报错信息能直接定位到文件第几行), `parts` = 该行切好的字段列表。不加 `start` 默认从 0 开始。

Java: `IntStream.range(0, list.size())` 手动配对, 或循环外自增计数器——enumerate 一行搞定。

---

## 17. try/except 异常转换(loader.py)

### 原代码

```python
try:
    status_code = txn_status_code(parts[4])
    ...
except BillValidationError:
    raise                                    # ① 自己抛的错: 原样上抛, 不加工
except (ValueError, ArithmeticError) as e:  # ② 底层类型错(字符串转数字失败等)
    raise BillValidationError(f"明细第 {lineno} 字段非法: ... -> {e}") from e
```

### 逐段标注

```python
try:            # 保护块: 里面任何一行抛异常都跳到匹配的 except
except A: raise                      # 已是业务异常 → 不包装直接上抛(保留原语义)
except (B, C) as e: raise ... from e # 底层异常 → 包装成业务异常再抛
                              └── from e: 保留原始异常为 __cause__(日志里能看到完整因果链)
```

**为什么要转换**: 上层(对账引擎/API)只想捕一种 `BillValidationError` 统一处理, 不该知道 "CSV 里字符串转 Decimal 会抛 ValueError" 这种底层细节。`except (A, B)` 元组写法 = 一个 except 同时捕多种异常。

Java 对照:

```java
try { ... }
catch (BillValidationError e) { throw e; }                    // ①
catch (NumberFormatException | ArithmeticException e) {       // ②
    throw new BillValidationError("... " + e.getMessage(), e); // e 传入构造器 ≈ from e
}
```

---

## 18. 集合去重与成员判断(matcher.py resolved_chn)

### 原代码

```python
resolved_chn: set[str] = set()          # 空集合(注意: {} 是空字典! 空集合必须写 set())
resolved_chn.add(dlog.channel_order_no) # 核销过的通道号入集
...
if chn in internal_by_chn or chn in resolved_chn:   # 成员判断
```

### 要点

- `x in set` 平均 O(1)(哈希表), 与字典同源; `x in list` 是 O(n) 线性扫
- 用途: 台账核销过的流水号, 长款反向扫描时**跳过**(否则"顺延后通道有、内部无"会被误报长款)
- 集合自动去重, 同一流水号 add 两遍也只有一个

Java: `Set<String>` + `contains()` 同款。

---

## 待补充

(后续疑问追加于此, 保持"原代码 → 逐段标注 → 推演 → 等价写法 → Java 对照 → 易错点"格式)
