"""物料命名规则解析器

解析《物料命名规则.xlsx》的「1.1物料分类和编码」sheet，生成分类 → 编码前缀
的规则表，供新增物料时自动生成内部料号。

编码规则（统一 10 位）：
    大类编码(2位) + 中类编码(2位) + 中小类编码(2位) + 流水码(4位)
    例：电子元器件 Resistor = 50|01|00|0001 → 5001000001

表格列结构（A-U）：
    A-G: 分类编码规则（大类/中类/中小类/流水码）
    H:   编码示例
    I-U: 料号属性（I=内部料号, J=料号名称, K=分类, L=供应商料号, M=供应商,
         N=规格, O=单位, P=备注, Q=位号, R=符号名, S=封装名, T=符号库名, U=封装库名）
    其中 Q-U 列仅「50 电子元器件」分类具备，其余分类无。
"""
import os
import openpyxl

SHEET_NAME = '1.1物料分类和编码'
# 列号映射（1-based）
COL_BIG_CODE = 1      # A 大类编码
COL_BIG_NAME = 2      # B 大类名称
COL_MID_CODE = 3      # C 中类编码
COL_MID_NAME = 4      # D 中类名称
COL_SUB_CODE = 5      # E 中小类编码
COL_SUB_NAME = 6      # F 中小类名称
COL_SEQ = 7           # G 流水码
COL_EXAMPLE = 8       # H 编码示例
COL_CATEGORY = 11     # K 分类
COL_REF = 17          # Q 位号
COL_SYMBOL_NAME = 18  # R 符号名
COL_FOOTPRINT = 19    # S 封装名
COL_SYMBOL_LIB = 20   # T 符号库名
COL_FOOTPRINT_LIB = 21  # U 封装库名

_DATA_START_ROW = 3  # 第 1 行标题，第 2 行表头，第 3 行起数据


class NamingRule:
    """单个分类的命名规则"""
    __slots__ = ('category', 'big_code', 'big_name', 'mid_code', 'mid_name',
                 'sub_code', 'sub_name', 'prefix', 'example', 'has_attr')

    def __init__(self, category, big_code, big_name, mid_code, mid_name,
                 sub_code, sub_name, example, has_attr):
        self.category = category
        self.big_code = big_code
        self.big_name = big_name
        self.mid_code = mid_code
        self.mid_name = mid_name
        self.sub_code = sub_code
        self.sub_name = sub_name
        self.prefix = f'{big_code}{mid_code}{sub_code}'  # 6 位编码前缀
        self.example = example
        self.has_attr = has_attr  # 是否有 Q-U 列属性（位号/符号名/封装名等）

    def to_dict(self):
        return {
            'category': self.category,
            'big_code': self.big_code,
            'big_name': self.big_name,
            'mid_code': self.mid_code,
            'mid_name': self.mid_name,
            'sub_code': self.sub_code,
            'sub_name': self.sub_name,
            'prefix': self.prefix,
            'example': self.example,
            'has_attr': self.has_attr,
        }

    def __repr__(self):
        return f'<NamingRule {self.category} prefix={self.prefix} attr={self.has_attr}>'


def _normalize(v):
    """去除空白，None/空串 归一化为 None"""
    if v is None:
        return None
    s = str(v).strip()
    return s if s else None


def load_naming_rules(path=None):
    """解析命名规则 Excel，返回去重后的分类规则列表（按大类/中类顺序）

    合并单元格：大类/中类编码合并到多行，需将左上角值展开到整个合并区域。
    分类去重：同一分类（如 Resistor）有多个重复行，取第一行。
    """
    if path is None:
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'BOM Master', '物料命名规则.xlsx')
    if not os.path.exists(path):
        return []

    wb = openpyxl.load_workbook(path, data_only=True)
    if SHEET_NAME not in wb.sheetnames:
        return []
    ws = wb[SHEET_NAME]

    # 合并单元格值展开：左上角值填充整个区域
    merged_val = {}
    for m in ws.merged_cells.ranges:
        val = ws.cell(m.min_row, m.min_col).value
        if val is not None:
            for r in range(m.min_row, m.max_row + 1):
                for c in range(m.min_col, m.max_col + 1):
                    merged_val.setdefault((r, c), val)

    def cell(r, c):
        v = ws.cell(r, c).value
        if v is None:
            v = merged_val.get((r, c))
        return _normalize(v)

    rules = []
    seen = set()
    for r in range(_DATA_START_ROW, ws.max_row + 1):
        category = cell(r, COL_CATEGORY)
        if not category:
            continue
        big_code = cell(r, COL_BIG_CODE)
        mid_code = cell(r, COL_MID_CODE)
        sub_code = cell(r, COL_SUB_CODE)
        if not (big_code and mid_code and sub_code):
            continue
        if category in seen:
            continue
        seen.add(category)
        has_attr = cell(r, COL_REF) is not None  # Q 列有值则该分类具备属性列
        rules.append(NamingRule(
            category=category,
            big_code=big_code,
            big_name=cell(r, COL_BIG_NAME),
            mid_code=mid_code,
            mid_name=cell(r, COL_MID_NAME),
            sub_code=sub_code,
            sub_name=cell(r, COL_SUB_NAME),
            example=cell(r, COL_EXAMPLE),
            has_attr=has_attr,
        ))
    return rules


def build_category_map(path=None):
    """返回 {分类名: NamingRule}，供快速查找"""
    return {rule.category: rule for rule in load_naming_rules(path)}


ITEM_TYPES = ('成品', '半成品', '原材料', '包材')


def item_type_for_big_name(big_name):
    """大类名称映射为物料类型。"""
    if big_name == '成品':
        return '成品'
    if big_name == '半成品':
        return '半成品'
    if big_name == '辅材类':
        return '包材'
    return '原材料'


def item_type_for_category(category, rules=None):
    """按分类/中类名称查找命名规则大类，并映射为物料类型。"""
    if not category:
        return '原材料'
    if rules is None:
        rules = load_naming_rules()
    for rule in rules:
        if rule.category == category or rule.mid_name == category:
            return item_type_for_big_name(rule.big_name)
    return '原材料'


if __name__ == '__main__':
    for rule in load_naming_rules():
        print(rule.to_dict())
