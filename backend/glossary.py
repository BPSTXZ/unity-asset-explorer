"""参数释义引擎：把 Unity 字段名/类名翻译成通俗中文，帮助理解脚本用处与参数含义。

三层来源：
1. Unity 引擎常见字段精确词典（exact=True）；
2. 游戏自定义字段按关键词推断（exact=False，标注“推测”）；
3. 类名按关键词 + 后缀推断脚本用处。
纯启发式，跨游戏通用；推断结果仅供参考。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# 离线英汉词典包（ECDICT 常用词子集，约 4.4 万词）：游戏/科技关键词未命中时按词兜底翻译
try:
    ENDICT: dict[str, str] = json.loads(
        (Path(__file__).parent / "data" / "endict.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    ENDICT = {}

# Unity 引擎常见字段（归一化小写、去 m_ 前缀后匹配）
UNITY_FIELDS = {
    "name": "名称",
    "enabled": "启用（1=开，0=关）",
    "isactive": "是否激活",
    "gameobject": "所属游戏对象",
    "script": "脚本引用",
    "tagstring": "标签",
    "tag": "标签",
    "layer": "层级",
    "localposition": "本地位置",
    "position": "位置",
    "localrotation": "本地旋转",
    "rotation": "旋转",
    "localscale": "本地缩放",
    "scale": "缩放",
    "anchoredposition": "UI 锚点位置",
    "anchoredposition3d": "UI 三维锚点位置",
    "sizedelta": "UI 尺寸（宽×高）",
    "pivot": "UI 中心点",
    "anchormin": "UI 锚点最小",
    "anchormax": "UI 锚点最大",
    "color": "颜色",
    "sprite": "精灵图引用",
    "material": "材质引用",
    "mesh": "网格引用",
    "text": "文本内容",
    "fontsize": "字号",
    "font": "字体",
    "alignment": "对齐方式",
    "richtext": "富文本开关",
    "raycasttarget": "是否接收射线（点击）",
    "maskable": "是否受遮罩",
    "intensity": "强度",
    "range": "范围",
    "speed": "速度",
    "volume": "音量",
    "pitch": "音调",
    "loop": "循环播放",
    "playonawake": "启动时自动播放",
    "clip": "音频片段引用",
    "mute": "静音",
    "time": "时间",
    "duration": "时长",
    "value": "数值",
    "minvalue": "最小值",
    "maxvalue": "最大值",
    "wholenumbers": "仅整数",
    "interactable": "可交互",
    "targetgraphic": "目标图形",
    "onclick": "点击事件",
    "content": "内容",
    "horizontal": "水平",
    "vertical": "垂直",
    "spacing": "间距",
    "padding": "内边距",
    "cellsize": "单元格尺寸",
    "constraintcount": "约束数量",
    "startcolor": "起始颜色",
    "endcolor": "结束颜色",
    "startsize": "起始大小",
    "endsize": "结束大小",
    "startlifetime": "起始生命周期",
    "endlifetime": "结束生命周期",
    "emissionrate": "发射速率",
    "maxparticles": "最大粒子数",
    "gravitymodifier": "重力修正",
    "simulationspeed": "模拟速度",
    "simulationtime": "模拟时间",
    "normalizedtime": "归一化时间（0~1）",
    "weight": "权重",
    "radius": "半径",
    "height": "高度",
    "width": "宽度",
    "depth": "深度",
    "angle": "角度",
    "direction": "方向",
    "center": "中心",
    "size": "尺寸",
    "offset": "偏移",
    "alpha": "透明度",
    "fillamount": "填充量",
    "fillmethod": "填充方式",
    "preserveaspect": "保持宽高比",
    "pixelsperunit": "每单位像素数",
    "sortingorder": "排序顺序",
    "sortinglayer": "排序层",
    "receiveshadows": "接收阴影",
    "castshadows": "投射阴影",
    "sharedmaterial": "共享材质",
    "bones": "骨骼",
    "rootbone": "根骨骼",
    "updatewhenoffscreen": "离屏时仍更新",
    "fileid": "文件标识（引用）",
    "pathid": "路径标识（引用）",
}

# 颜色分量
COLOR_COMPONENTS = {"r": "红色分量", "g": "绿色分量", "b": "蓝色分量", "a": "透明度分量",
                    "x": "X 分量", "y": "Y 分量", "z": "Z 分量", "w": "W 分量"}

# 游戏自定义字段关键词（小写词 → 中文）
KEYWORDS = {
    "speed": "速度", "velocity": "速度", "accel": "加速度", "acceleration": "加速度",
    "health": "生命", "hp": "生命", "life": "生命", "lives": "生命数",
    "damage": "伤害", "attack": "攻击", "atk": "攻击", "power": "强度", "strength": "力量",
    "defense": "防御", "def": "防御", "armor": "护甲", "resist": "抗性",
    "price": "价格", "cost": "花费", "gold": "金币", "coin": "金币", "coins": "金币",
    "money": "货币", "currency": "货币", "cash": "现金", "gem": "宝石", "gems": "宝石",
    "count": "数量", "num": "数量", "number": "数量", "amount": "数量", "quantity": "数量",
    "max": "最大", "min": "最小", "limit": "上限", "cap": "上限",
    "time": "时间", "duration": "时长", "delay": "延迟", "interval": "间隔", "timeout": "超时",
    "rate": "比率", "chance": "概率", "probability": "概率", "prob": "概率", "odds": "几率",
    "level": "等级", "lv": "等级", "lvl": "等级", "exp": "经验", "experience": "经验",
    "score": "分数", "point": "分数", "points": "分数",
    "color": "颜色", "colour": "颜色", "size": "尺寸", "width": "宽", "height": "高",
    "scale": "缩放", "position": "位置", "pos": "位置", "offset": "偏移",
    "enabled": "启用", "active": "激活", "visible": "可见", "show": "显示", "hide": "隐藏",
    "text": "文本", "string": "字符串", "message": "消息", "msg": "消息",
    "name": "名称", "title": "标题", "id": "标识", "index": "索引", "key": "键",
    "target": "目标", "source": "来源", "dest": "目的地", "destination": "目的地",
    "start": "起始", "end": "结束", "begin": "开始", "finish": "完成",
    "length": "长度", "radius": "半径", "range": "范围", "distance": "距离",
    "angle": "角度", "rotation": "旋转", "rotate": "旋转", "force": "力",
    "multiplier": "倍率", "mult": "倍率", "factor": "系数", "ratio": "比例",
    "bonus": "加成", "reward": "奖励", "unlock": "解锁", "lock": "锁定", "locked": "锁定",
    "cooldown": "冷却", "cd": "冷却", "spawn": "生成", "respawn": "重生",
    "move": "移动", "movement": "移动", "jump": "跳跃", "anim": "动画", "animation": "动画",
    "sound": "音效", "audio": "音频", "sfx": "音效", "music": "音乐", "volume": "音量",
    "image": "图像", "sprite": "精灵图", "texture": "贴图", "icon": "图标", "photo": "图片",
    "dialog": "对话", "dialogue": "对话", "chat": "聊天", "speech": "语音",
    "quest": "任务", "mission": "任务", "task": "任务", "item": "物品", "inventory": "背包",
    "equip": "装备", "skill": "技能", "ability": "能力", "buff": "增益", "debuff": "减益",
    "enemy": "敌人", "monster": "怪物", "player": "玩家", "character": "角色", "hero": "英雄",
    "wave": "波次", "round": "回合", "stage": "关卡", "slot": "槽位", "grid": "网格",
    "puzzle": "拼图", "piece": "碎片", "tile": "格子", "cell": "单元格", "board": "棋盘",
    "shop": "商店", "buy": "购买", "sell": "出售", "offer": "优惠", "discount": "折扣",
    "timer": "计时", "counter": "计数", "progress": "进度", "percent": "百分比",
    "random": "随机", "seed": "随机种子", "weight": "权重", "priority": "优先级",
    "duration": "时长", "frequency": "频率", "threshold": "阈值", "tolerance": "容差",
    "input": "输入", "output": "输出", "result": "结果", "state": "状态", "status": "状态",
    "type": "类型", "kind": "种类", "mode": "模式", "flag": "标志", "option": "选项",
    "data": "数据", "config": "配置", "settings": "设置", "param": "参数", "params": "参数",
    "list": "列表", "array": "数组", "table": "表", "map": "映射", "pool": "池",
    "parent": "父级", "child": "子级", "children": "子级", "root": "根", "node": "节点",
    "left": "左", "right": "右", "top": "上", "bottom": "下", "up": "上", "down": "下",
    "horizontal": "水平", "vertical": "垂直", "center": "中心", "middle": "中间",
    "first": "首个", "last": "末尾", "next": "下一个", "prev": "上一个", "previous": "上一个",
    "current": "当前", "default": "默认", "total": "总计", "sum": "总和", "avg": "平均",
    "is": "是否", "has": "是否有", "can": "能否", "should": "应当", "use": "使用", "used": "已用",
    "on": "开启", "off": "关闭", "auto": "自动", "manual": "手动", "global": "全局", "local": "本地",
    "base": "基础", "extra": "额外", "additional": "附加", "initial": "初始", "final": "最终",
    "new": "新", "old": "旧", "temp": "临时", "tmp": "临时", "cache": "缓存", "buffer": "缓冲",
    "step": "步骤", "phase": "阶段", "tick": "节拍", "frame": "帧", "loop": "循环",
    "min": "最小", "max": "最大", "clamp": "钳制", "lerp": "插值", "smooth": "平滑",
    "spawn": "生成", "despawn": "消除", "create": "创建", "destroy": "销毁", "remove": "移除",
    "add": "增加", "subtract": "减少", "multiply": "乘", "divide": "除",
    "reward": "奖励", "penalty": "惩罚", "score": "得分", "combo": "连击", "streak": "连胜",
    "energy": "能量", "mana": "法力", "stamina": "耐力", "ammo": "弹药", "bullet": "子弹",
    "weapon": "武器", "gun": "枪", "sword": "剑", "shield": "盾",
    "boss": "首领", "minion": "小怪", "npc": "NPC", "avatar": "化身", "skin": "皮肤",
    "costume": "服装", "outfit": "套装", "hair": "头发", "face": "脸", "body": "身体",
    "emotion": "情绪", "mood": "心情", "expression": "表情", "pose": "姿势", "gesture": "手势",
    "scene": "场景", "world": "世界", "map": "地图", "zone": "区域", "area": "区域",
    "room": "房间", "door": "门", "chest": "宝箱", "treasure": "宝藏",
    "gift": "礼物", "daily": "每日", "weekly": "每周", "event": "活动", "season": "赛季",
    "pass": "通行证", "battle": "战斗", "war": "战争", "fight": "战斗", "combat": "战斗",
    "win": "胜利", "lose": "失败", "loss": "失败", "draw": "平局", "victory": "胜利",
    "rank": "排名", "rating": "评分", "star": "星级", "stars": "星级", "tier": "层级",
    "vip": "VIP", "premium": "高级", "free": "免费", "paid": "付费", "ad": "广告", "ads": "广告",
}

# 类名关键词
CLASS_WORDS = {
    "dialog": "对话框", "dialogue": "对话", "audio": "音频", "sound": "音效", "music": "音乐",
    "event": "活动", "photo": "图片", "image": "图像", "picture": "图片", "gallery": "画廊",
    "puzzle": "拼图", "player": "玩家", "enemy": "敌人", "item": "物品", "shop": "商店",
    "quest": "任务", "skill": "技能", "inventory": "背包", "camera": "相机", "ui": "界面",
    "button": "按钮", "window": "窗口", "menu": "菜单", "hud": "HUD", "game": "游戏",
    "level": "关卡", "score": "分数", "coin": "金币", "gold": "金币", "money": "货币",
    "reward": "奖励", "slot": "槽位", "farm": "农场", "battle": "战斗", "char": "角色",
    "character": "角色", "hero": "英雄", "anim": "动画", "animation": "动画", "particle": "粒子",
    "timer": "计时", "save": "存档", "config": "配置", "data": "数据", "load": "加载",
    "fullhd": "高清", "marathon": "马拉松活动", "odyssey": "奥德赛活动", "fakomat": "Fakomat",
    "prestige": "声望", "offer": "优惠", "special": "特殊", "daily": "每日", "calendar": "日历",
    "spinner": "转盘", "wheel": "转盘", "dice": "骰子", "card": "卡牌", "deck": "卡组",
    "grid": "网格", "board": "棋盘", "tile": "格子", "match": "匹配", "merge": "合并",
    "spawn": "生成", "pool": "池", "manager": "管理", "controller": "控制", "system": "系统",
    "helper": "辅助", "handler": "处理", "service": "服务", "provider": "提供", "factory": "工厂",
    "builder": "构建", "generator": "生成", "container": "容器", "view": "视图", "model": "模型",
    "component": "组件", "behaviour": "行为", "mono": "Mono", "script": "脚本", "object": "对象",
    "loader": "加载", "downloader": "下载", "uploader": "上传", "network": "网络", "http": "HTTP",
    "analytics": "统计", "track": "追踪", "log": "日志", "debug": "调试", "test": "测试",
    "input": "输入", "touch": "触摸", "gesture": "手势", "drag": "拖拽", "scroll": "滚动",
    "layout": "布局", "canvas": "画布", "render": "渲染", "shader": "着色器", "material": "材质",
    "texture": "贴图", "sprite": "精灵", "font": "字体", "text": "文本", "label": "标签",
    "progress": "进度", "bar": "条", "slider": "滑块", "toggle": "开关", "checkbox": "复选",
    "dropdown": "下拉", "list": "列表", "table": "表格", "tab": "标签页", "page": "页面",
    "popup": "弹窗", "toast": "提示", "notification": "通知", "alert": "警告", "confirm": "确认",
    "reward": "奖励", "chest": "宝箱", "gift": "礼物", "bonus": "加成", "boost": "加速",
    "booster": "道具", "power": "能量", "energy": "能量", "life": "生命", "health": "生命",
    "weapon": "武器", "bullet": "子弹", "projectile": "弹射物", "explosion": "爆炸", "effect": "特效",
    "vfx": "特效", "sfx": "音效", "voice": "语音", "narrator": "旁白", "subtitle": "字幕",
    "localization": "本地化", "language": "语言", "translate": "翻译", "i18n": "国际化",
    "settings": "设置", "options": "选项", "preferences": "偏好", "profile": "档案", "account": "账户",
    "login": "登录", "auth": "鉴权", "user": "用户", "friend": "好友", "social": "社交",
    "chat": "聊天", "message": "消息", "mail": "邮件", "inbox": "收件箱", "news": "新闻",
    "banner": "横幅", "icon": "图标", "avatar": "头像", "badge": "徽章", "medal": "勋章",
    "rank": "排名", "leaderboard": "排行榜", "achievement": "成就", "trophy": "奖杯", "stat": "统计",
    "stats": "统计", "counter": "计数", "tracker": "追踪", "monitor": "监控", "watcher": "监视",
    "scheduler": "调度", "queue": "队列", "stack": "栈", "buffer": "缓冲", "cache": "缓存",
    "session": "会话", "state": "状态", "machine": "机", "fsm": "状态机", "transition": "过渡",
    "tween": "补间", "ease": "缓动", "curve": "曲线", "path": "路径", "route": "路由",
    "navigation": "导航", "nav": "导航", "agent": "代理", "ai": "AI", "brain": "大脑",
    "decision": "决策", "behavior": "行为", "behaviour": "行为", "action": "动作", "command": "命令",
    "signal": "信号", "event": "事件", "listener": "监听", "observer": "观察者", "subscriber": "订阅",
    "publisher": "发布", "broker": "代理", "dispatcher": "分发", "emitter": "发射", "receiver": "接收",
    "location": "地点", "activity": "活动", "change": "切换", "small": "小型", "big": "大型", "custom": "自定义",
    "fx": "特效", "fly": "飞行", "fake": "虚假", "lean": "倾斜", "leave": "离开",
    "logout": "退出", "guest": "访客", "bio": "简介", "clicker": "点击器", "cheat": "作弊", "cheats": "作弊",
    "screen": "屏幕", "full": "全", "album": "相册", "splash": "闪屏", "seed": "种子",
    "tutorial": "教程", "loyalty": "忠诚度", "northern": "北方", "pass": "通行证", "season": "赛季",
    "multiply": "倍增", "start": "开始", "loop": "循环", "looped": "循环", "inapp": "应用内",
    "lootbox": "战利品箱", "loot": "战利品", "offline": "离线", "online": "在线", "internet": "网络",
    "wifi": "WiFi", "no": "无", "starter": "新手", "pack": "礼包", "bundle": "礼包",
    "friday": "星期五", "black": "黑色", "back": "返回", "as": "作为", "up": "提升",
    "cyber": "网络", "monday": "星期一", "halloween": "万圣节", "october": "十月", "title": "标题",
    "rewind": "回退", "serializable": "可序列化", "grow": "成长", "impulse": "冲动",
}

# 类名后缀（角色）
CLASS_SUFFIX = {
    "manager": "管理器", "controller": "控制器", "loader": "加载器", "component": "组件",
    "view": "视图", "window": "窗口", "item": "项", "config": "配置", "data": "数据",
    "system": "系统", "helper": "辅助工具", "handler": "处理器", "container": "容器",
    "generator": "生成器", "provider": "提供者", "service": "服务", "factory": "工厂",
    "builder": "构建器", "state": "状态", "info": "信息", "settings": "设置", "page": "页面",
    "popup": "弹窗", "panel": "面板", "widget": "控件", "element": "元素", "entry": "条目",
    "record": "记录", "row": "行", "cell": "单元格", "slot": "槽位", "group": "组",
    "collection": "集合", "list": "列表", "array": "数组", "map": "映射", "pool": "池",
    "queue": "队列", "stack": "栈", "cache": "缓存", "buffer": "缓冲", "tracker": "追踪器",
    "monitor": "监控器", "watcher": "监视器", "scheduler": "调度器", "dispatcher": "分发器",
    "emitter": "发射器", "receiver": "接收器", "listener": "监听器", "observer": "观察者",
    "agent": "代理", "driver": "驱动", "engine": "引擎", "core": "核心", "base": "基类",
    "abstract": "抽象", "interface": "接口", "impl": "实现", "wrapper": "包装", "adapter": "适配器",
    "proxy": "代理", "decorator": "装饰器", "strategy": "策略", "policy": "策略", "rule": "规则",
    "validator": "校验器", "checker": "检查器", "tester": "测试器", "mock": "模拟", "stub": "桩",
    "player": "播放器", "recorder": "录制器", "renderer": "渲染器", "painter": "绘制器",
    "drawer": "绘制器", "writer": "写入器", "reader": "读取器", "parser": "解析器",
    "serializer": "序列化器", "deserializer": "反序列化器", "encoder": "编码器", "decoder": "解码器",
    "converter": "转换器", "transformer": "变换器", "mapper": "映射器", "resolver": "解析器",
    "finder": "查找器", "searcher": "搜索器", "selector": "选择器", "picker": "选择器",
    "filter": "过滤器", "sorter": "排序器", "comparer": "比较器", "matcher": "匹配器",
    "spawner": "生成器", "creator": "创建器", "maker": "制造器", "producer": "生产者",
    "consumer": "消费者", "client": "客户端", "server": "服务端", "host": "主机", "peer": "对端",
    "connection": "连接", "socket": "套接字", "channel": "通道", "stream": "流", "pipe": "管道",
    "tube": "管道", "wire": "线路", "link": "链接", "reference": "引用", "ref": "引用",
    "pointer": "指针", "handle": "句柄", "token": "令牌", "ticket": "票据", "pass": "通行证",
    "key": "钥匙", "lock": "锁", "gate": "门", "barrier": "屏障", "wall": "墙", "floor": "地板",
    "ceiling": "天花板", "roof": "屋顶", "room": "房间", "house": "房屋", "building": "建筑",
    "city": "城市", "world": "世界", "planet": "星球", "star": "恒星", "sun": "太阳", "moon": "月亮",
}


# 科技 / Unity / 渲染 / 音频术语（优先于通用词典，避免 render→回报、channel→海峡 等误译）
TECH_WORDS = {
    "render": "渲染", "rendering": "渲染", "renderer": "渲染器", "channel": "通道", "channels": "通道",
    "preview": "预览", "default": "默认", "fx": "特效",
    "envelope": "包络", "bias": "偏置", "impulse": "脉冲", "mip": "多级渐远", "mipmap": "多级渐远贴图",
    "mipbias": "多级渐远偏置", "texture": "贴图", "texel": "纹素", "shader": "着色器", "mesh": "网格",
    "vertex": "顶点", "vertices": "顶点", "normal": "法线", "tangent": "切线", "binormal": "副法线",
    "uv": "UV坐标", "uv0": "UV0", "uv1": "UV1", "blend": "混合", "blending": "混合", "cull": "剔除",
    "culling": "剔除", "stencil": "模板", "buffer": "缓冲", "frame": "帧", "framerate": "帧率",
    "pixel": "像素", "voxel": "体素", "sprite": "精灵图", "atlas": "图集", "glyph": "字形",
    "kerning": "字距", "ligature": "连字", "descender": "下伸部", "ascender": "上伸部",
    "baseline": "基线", "hinting": "字形微调", "antialias": "抗锯齿", "antialiasing": "抗锯齿",
    "anisotropic": "各向异性", "bilinear": "双线性", "trilinear": "三线性", "depth": "深度",
    "quality": "质量", "forward": "前向", "deferred": "延迟", "shadow": "阴影", "shadows": "阴影",
    "lighting": "光照", "lightmap": "光照贴图", "reflection": "反射", "refraction": "折射",
    "ambient": "环境", "occlusion": "遮蔽", "bloom": "泛光", "flare": "光晕", "vignette": "暗角",
    "grain": "颗粒", "chromatic": "色差", "aberration": "像差", "distortion": "畸变",
    "saturation": "饱和度", "contrast": "对比度", "brightness": "亮度", "exposure": "曝光",
    "gamma": "伽马", "tone": "色调", "tonemapping": "色调映射", "mapping": "映射", "curve": "曲线",
    "decay": "衰减", "sustain": "延持", "release": "释放", "pitch": "音高",
    "pan": "声像", "reverb": "混响", "echo": "回声", "chorus": "合唱", "flanger": "镶边",
    "phaser": "相位", "compressor": "压缩器", "limiter": "限制器", "equalizer": "均衡器",
    "filter": "滤波器", "cutoff": "截止", "resonance": "共振", "sample": "采样", "samples": "采样",
    "sample rate": "采样率", "samplerate": "采样率", "frequency": "频率", "amplitude": "振幅",
    "waveform": "波形", "sine": "正弦", "square": "方波", "sawtooth": "锯齿", "triangle": "三角",
    "noise": "噪声", "white": "白", "pink": "粉红", "clip": "片段", "loop": "循环", "fade": "淡入淡出",
    "crossfade": "交叉淡化", "doppler": "多普勒", "rolloff": "衰减", "spatial": "空间",
    "spatialize": "空间化", "occlude": "遮挡", "obstruction": "障碍", "collision": "碰撞",
    "collider": "碰撞体", "rigidbody": "刚体", "trigger": "触发器", "raycast": "射线检测",
    "hit": "命中", "overlap": "重叠", "bounds": "边界", "bounding": "包围", "gizmo": "辅助图标",
    "pivot": "轴心", "anchor": "锚点", "rect": "矩形", "canvas": "画布", "viewport": "视口",
    "scroll": "滚动", "scrollbar": "滚动条", "slider": "滑块", "toggle": "开关", "dropdown": "下拉",
    "input": "输入", "output": "输出", "pointer": "指针", "cursor": "光标", "hover": "悬停",
    "press": "按下", "drag": "拖拽", "swipe": "滑动", "pinch": "捏合", "twist": "扭转",
    "gesture": "手势", "touch": "触摸", "click": "点击", "doubleclick": "双击", "focus": "焦点",
    "select": "选择", "selected": "已选", "highlight": "高亮", "navigation": "导航",
    "transition": "过渡", "animation": "动画", "animator": "动画控制器", "anim": "动画",
    "keyframe": "关键帧", "timeline": "时间轴", "duration": "时长", "delay": "延迟",
    "interval": "间隔", "elapsed": "已用时间", "remaining": "剩余", "countdown": "倒计时",
    "timer": "计时器", "stopwatch": "秒表", "timestamp": "时间戳", "delta": "增量", "deltatime": "帧间隔",
    "lerp": "插值", "slerp": "球面插值", "clamp": "钳制", "smooth": "平滑", "easing": "缓动",
    "ease": "缓动", "tween": "补间", "spring": "弹簧", "damping": "阻尼", "stiffness": "刚度",
    "velocity": "速度", "acceleration": "加速度", "deceleration": "减速度", "gravity": "重力",
    "mass": "质量", "drag": "阻力", "friction": "摩擦", "bounce": "弹跳", "bounciness": "弹性",
    "force": "力", "torque": "扭矩", "angular": "角", "rotation": "旋转", "rotate": "旋转",
    "scale": "缩放", "position": "位置", "local": "本地", "world": "世界", "space": "空间",
    "transform": "变换", "parent": "父级", "child": "子级", "root": "根", "bone": "骨骼",
    "skeleton": "骨架", "skin": "蒙皮", "skinned": "蒙皮", "weight": "权重", "weights": "权重",
    "blendshape": "融合变形", "morph": "变形", "target": "目标", "constraint": "约束",
    "ik": "反向动力学", "fk": "正向动力学", "retarget": "重定向", "avatar": "化身",
    "humanoid": "人形", "generic": "通用", "muscle": "肌肉", "pose": "姿势", "bind": "绑定",
    "bindpose": "绑定姿势", "inverse": "逆", "matrix": "矩阵", "quaternion": "四元数",
    "euler": "欧拉", "vector": "向量", "scalar": "标量", "normalize": "归一化", "magnitude": "模长",
    "direction": "方向", "distance": "距离", "radius": "半径", "height": "高度", "width": "宽度",
    "size": "尺寸", "offset": "偏移", "center": "中心", "extent": "范围", "min": "最小", "max": "最大",
    "range": "范围", "threshold": "阈值", "tolerance": "容差", "precision": "精度", "epsilon": "极小值",
    "random": "随机", "seed": "随机种子", "shuffle": "打乱", "permutation": "排列",
    "instance": "实例", "instantiate": "实例化", "prefab": "预制体", "clone": "克隆", "pool": "池",
    "spawn": "生成", "despawn": "消除", "destroy": "销毁", "create": "创建", "init": "初始化",
    "initialize": "初始化", "setup": "设置", "config": "配置", "configure": "配置", "settings": "设置",
    "option": "选项", "options": "选项", "preference": "偏好", "parameter": "参数", "param": "参数",
    "argument": "参数", "property": "属性", "field": "字段", "attribute": "特性", "component": "组件",
    "module": "模块", "system": "系统", "manager": "管理器", "controller": "控制器", "handler": "处理器",
    "listener": "监听器", "observer": "观察者", "event": "事件", "callback": "回调", "delegate": "委托",
    "signal": "信号", "message": "消息", "notification": "通知", "broadcast": "广播", "dispatch": "分发",
    "queue": "队列", "stack": "栈", "list": "列表", "array": "数组", "dict": "字典", "map": "映射",
    "set": "集合", "collection": "集合", "enumerable": "可枚举", "iterator": "迭代器", "index": "索引",
    "key": "键", "value": "值", "pair": "键值对", "entry": "条目", "item": "项", "element": "元素",
    "node": "节点", "tree": "树", "graph": "图", "path": "路径", "route": "路由", "link": "链接",
    "reference": "引用", "ref": "引用", "pointer": "指针", "handle": "句柄", "id": "标识", "guid": "全局标识",
    "hash": "哈希", "hashcode": "哈希码", "checksum": "校验和", "crc": "循环冗余校验",
    "serialize": "序列化", "deserialize": "反序列化", "encode": "编码", "decode": "解码",
    "encrypt": "加密", "decrypt": "解密", "compress": "压缩", "decompress": "解压缩",
    "parse": "解析", "format": "格式", "validate": "校验", "verify": "验证", "check": "检查",
    "test": "测试", "debug": "调试", "log": "日志", "trace": "追踪", "warn": "警告", "error": "错误",
    "exception": "异常", "assert": "断言", "breakpoint": "断点", "profiler": "性能分析",
    "benchmark": "基准测试", "performance": "性能", "optimize": "优化", "cache": "缓存",
    "lazy": "延迟", "preload": "预加载", "load": "加载", "unload": "卸载", "reload": "重载",
    "refresh": "刷新", "update": "更新", "upgrade": "升级", "patch": "补丁", "version": "版本",
    "build": "构建", "compile": "编译", "deploy": "部署", "release": "发布", "bundle": "资源包",
    "asset": "资源", "assets": "资源", "resource": "资源", "resources": "资源", "dependency": "依赖",
    "import": "导入", "export": "导出", "save": "保存", "load": "加载", "backup": "备份",
    "restore": "恢复", "reset": "重置", "clear": "清空", "flush": "刷新", "commit": "提交",
    "apply": "应用", "revert": "还原", "undo": "撤销", "redo": "重做", "sync": "同步", "async": "异步",
    "await": "等待", "task": "任务", "thread": "线程", "process": "进程", "job": "作业", "worker": "工作线程",
    "parallel": "并行", "concurrent": "并发", "lock": "锁", "mutex": "互斥锁", "semaphore": "信号量",
    "timeout": "超时", "retry": "重试", "attempt": "尝试", "fail": "失败", "success": "成功",
    "pending": "待处理", "running": "运行中", "paused": "已暂停", "stopped": "已停止", "done": "完成",
    "ready": "就绪", "idle": "空闲", "busy": "忙碌", "active": "激活", "inactive": "未激活",
    "enable": "启用", "disable": "禁用", "enabled": "启用", "disabled": "禁用", "visible": "可见",
    "invisible": "不可见", "hidden": "隐藏", "show": "显示", "hide": "隐藏", "open": "打开", "close": "关闭",
    "expand": "展开", "collapse": "折叠", "lock": "锁定", "unlock": "解锁", "locked": "锁定", "unlocked": "已解锁",
    "part": "部件", "parts": "部件", "piece": "碎片", "segment": "段", "section": "区段", "block": "块",
    "chunk": "块", "tile": "图块", "cell": "单元格", "grid": "网格", "board": "棋盘", "slot": "槽位",
    "guard": "守卫", "booster": "助推道具", "prestige": "声望", "affinity": "好感度", "vitraj": "彩窗",
    "material": "材质", "materials": "材质", "hold": "保持", "forever": "永久", "custom": "自定义",
    "shape": "形状", "source": "来源", "definition": "定义", "time": "时间", "global": "全局",
    "drop": "掉落", "drops": "掉落", "collection": "收集", "collect": "收集", "viz": "可视化",
    "visual": "视觉", "grass": "草", "ore": "矿石", "timber": "木材", "def": "定义", "spawn": "生成",
    "pickup": "拾取", "loot": "战利品", "node": "节点", "work": "工作", "behavior": "行为",
    "pair": "配对", "npc": "NPC", "creature": "生物", "puppet": "傀儡", "interactor": "交互器",
}


def _words(name: str) -> list[str]:
    n = re.sub(r"^m_", "", name)
    n = n.lstrip("_")
    n = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", n)
    n = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", n)
    return [p.lower() for p in re.split(r"[_\s\-.]+", n) if p]


def _leaf(path: str) -> str:
    toks = re.findall(r"[^.\[\]]+", path)
    return toks[-1] if toks else path


def _lookup(w: str, table: dict) -> str:
    """精确命中优先，其次尝试常见复数还原（photos→photo、abilities→ability）。"""
    if w in table:
        return table[w]
    if len(w) > 3 and w.endswith("ies"):
        s = w[:-3] + "y"
        if s in table:
            return table[s]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        s = w[:-1]
        if s in table:
            return table[s]
    if len(w) > 3 and w.endswith("es"):
        s = w[:-2]
        if s in table:
            return table[s]
    return ""


def explain_field(path: str, ftype: str = "") -> dict:
    """返回 {name, zh, exact}：字段名、中文释义、是否精确。"""
    leaf = _leaf(path)
    low = re.sub(r"^m_", "", leaf.lower()).lstrip("_")
    if low in UNITY_FIELDS:
        return {"name": leaf, "zh": UNITY_FIELDS[low], "exact": True}
    if low in COLOR_COMPONENTS:
        return {"name": leaf, "zh": COLOR_COMPONENTS[low], "exact": True}
    words = _words(leaf)
    # 音频/视频 + player → 播放器
    parts = []
    for w in words:
        if w == "player" and any(x in words for x in ("audio", "sound", "music", "video", "anim", "animation")):
            parts.append("播放器")
        else:
            zh = _lookup(w, KEYWORDS) or _lookup(w, TECH_WORDS) or _lookup(w, ENDICT)
            if zh:
                parts.append(zh)
    if parts:
        return {"name": leaf, "zh": "".join(parts), "exact": False}
    return {"name": leaf, "zh": "", "exact": False}


def explain_class(cls: str) -> str:
    if not cls:
        return ""
    words = _words(cls)
    suffix_word = next((w for w in reversed(words) if w in CLASS_SUFFIX), "")
    suffix = CLASS_SUFFIX.get(suffix_word, "")
    parts = []
    for w in words:
        if w == suffix_word:
            continue
        if w == "player" and any(x in words for x in ("audio", "sound", "music", "video", "anim", "animation")):
            parts.append("播放器")
        else:
            zh = _lookup(w, CLASS_WORDS) or _lookup(w, TECH_WORDS) or _lookup(w, ENDICT)
            if zh:
                parts.append(zh)
    desc = "".join(parts)
    if suffix and suffix not in desc:
        desc += suffix
    return desc


# ---------------- 关键参数分类（游戏性强的词，避免通用 UI/引擎词） ----------------

CATEGORY_ZH = {
    "physics_move": "物理 & 移动",
    "survival": "生存",
    "combat": "战斗属性",
    "state_flag": "状态标记",
    "inventory": "背包 & 资源",
    "progress": "进度",
    "story": "剧情变量",
}
# 消歧优先级：越靠前越具体
CATEGORY_PRIORITY = ["story", "combat", "survival", "physics_move", "inventory", "progress", "state_flag"]

CATEGORY_WORDS = {
    "physics_move": set("""speed velocity accel acceleration decel deceleration jump force gravity mass drag
        friction bounce bounciness move movement walk run sprint dash fly flight swim climb rotate rotation
        angular turn steer steering thrust boost impulse momentum inertia rigidbody collider grounded airborne
        slope slide teleport warp hover fall falling landing launch trajectory physics kinematic knockback
        recoil movespeed walkspeed runspeed jumpforce jumpheight turnspeed gravityscale fallspeed maxspeed
        aircontrol dashforce boostforce movementspeed rotationspeed angularspeed maxvelocity terminalvelocity
        stepoffset skinwidth slopeangle maxslope dashspeed sprintspeed swimspeed flyspeed climbspeed""".split()),
    "survival": set("""health hp life lives vitality stamina energy mana oxygen breath hunger thirst defense
        def armor resist resistance toughness resilience regen regeneration regenerate heal healing lifesteal
        vampirism absorb absorption immunity immune invulnerable invincibility mortal death die dead alive
        respawn revive resurrection bleed bleeding poison poisoned burn burning chill chilled shock shocked
        curse cursed disease sick illness wound injury trauma fatigue exhaustion sanity madness corruption
        toxicity radiation maxhealth currenthealth healthregen damageresist damagereduction tenacity healamount
        healrate regenrate healthpersecond liferegen manaregen energyregen staminaregen armorpen magicresist
        physicalresist elementalresist blockchance dodgechance parrychance critresist""".split()),
    "combat": set("""attack atk damage dmg power strength weapon gun sword blade shield ammo ammunition bullet
        projectile fire shoot reload crit critical hit strike block parry dodge evade combat battle fight enemy
        boss minion mob aggro threat cooldown cd skill ability buff debuff spell cast accuracy spread penetration
        pierce piercing explosive blast dps attackspeed attackdamage attackpower critchance critdamage
        critmultiplier firerate reloadtime magazine clip shots stun stagger summon pet companion familiar golem
        elemental undead demon dragon beast creature monster target targeting aim aiming lockon homing hitscan
        hitbox hurtbox iframe superarmor hyperarmor poise interrupt channel channeling casting gcd charges charge
        charged finisher execute execution backstab ambush headshot weakpoint slashing bludgeoning magical
        physical true pure chaos slash pierce blunt attacks weaponrange attackrange combopoints rage fury berserk
        enrage enraged bash slam cleave whirlwind fireball frostbolt lightning meteor blizzard nova detonate
        ignite combustion dot hot aoe splash multishot rapidfire burst sniper rifle pistol shotgun cannon mortar
        grenade mine trap turret skillpower spellpower attackrange casttime castspeed""".split()),
    "state_flag": set("""locked unlock unlocked lock active inactive visible invisible hidden hide show frozen
        freeze paused pause mute muted silent invincible godmode stealth cloaked stunned sleep awake disabled
        selected highlighted focused hovered pressed toggled checked expanded collapsed opened closed shown
        displayed rendered drawn updated dirty changed modified saved loaded initialized started stopped running
        playing finished done ready busy idle waiting pending failed success error valid invalid available
        unavailable accessible permitted allowed denied granted revoked acquired lost found missing present
        absent existing null empty full incomplete partial equipped unequipped worn held carried stored deposited
        withdrawn transferred dropped discarded consumed used activated applied discovered visited cleared
        beaten completed unlocked purchased bought sold traded crafted forged upgraded enhanced refined""".split()),
    "inventory": set("""item items inventory equip equipment gear slot slots bag backpack pouch chest treasure
        gold coin coins money currency cash gem gems diamond diamonds jewel jewels loot drop pickup collect stack
        capacity carry hold own owned possession resource resources material materials ingredient ingredients
        craft crafting recipe forge upgrade enhance refine price cost buy sell shop store purchase vendor trade
        exchange consumable potion food drink elixir rune runes artifact relic shard shards fragment
        fragments essence dust ore ingot herb blueprint schematic token tokens
        ticket tickets coupon voucher gift gifts reward rewards bonus booster boosters powerup powerups
        collectible collectibles stash storage warehouse depot crate bundle outfit
        costume skin skins cosmetic cosmetics appearance wardrobe inventorysize maxslots slotcount itemcount
        stacksize maxstack carryweight weightlimit encumbrance pickuprange autoloot autopickup dropchance droprate
        rewardpool gacha pull reroll pity guarantee banner wishlist favorite""".split()),
    "progress": set("""level lv lvl exp experience xp score progress percent percentage stage chapter
        episode wave tier rank rating star stars prestige rebirth ascension milestone achievement
        achievements trophy trophies quest quests mission missions task tasks objective objectives goal goals
        complete completed completion discovered visited cleared beaten win victory highscore
        streak combo skillpoint talent perk renown fame glory honor badge badges medal medals challenge challenges
        bounty contract expedition campaign dungeon raid floor depth traveled explored revealed checklist todo
        progressbar completionrate questlog questline mainquest sidequest dailyquest weeklyquest
        queststage queststep questprogress missionstatus objectivecomplete levelup levelrequirement exprequirement
        exptolevel nextlevel maxlevel currentlevel playerlevel characterlevel accountlevel battlepasslevel
        starcount scoremultiplier pointsmultiplier leaderboard ranking ranked division league checkpoint
        savepoint respawnpoint autosave playthrough attempt tries attempts deaths kills killcount enemykills
        bosskills headshots shotsfired shotshit damagedealt damagetaken healingdone distancetraveled timeplayed
        playtime sessiontime gametime countdown timeleft timelimit""".split()),
    "story": set("""dialog dialogue dialogues conversation conversations talk talks speech speeches narrative
        narration story stories plot plots lore journal journals diary diaries note notes letter letters mail
        message messages msg subtitle subtitles caption captions voice voices narrator npc npcs relationship
        relationships affinity affection love romance trust friendship reputation karma morality moral choice
        choices decision decisions branch branches route routes ending endings cutscene cutscenes cinematic
        cinematics arc saga tale tales legend legends chronicle backstory flashback memory memories vision prophecy
        destiny fate dialogueid talkid conversationid storyid plotflag narrativeflag dialoguetree ink yarn twine
        renpy rpgmaker dialoguenode storynode branchnode choicenode endingnode dialogueline storyline plotline
        voiceline dialogtext storytext narrativetext dialogcontent storycontent dialogdata storydata dialogconfig
        storyconfig dialogvariable storyvariable dialogflag storyflag dialogswitch storyswitch dialogcondition
        storycondition dialogtrigger storytrigger dialogevent storyevent dialogsequence storysequence dialogbranch
        storybranch dialogchoice storychoice dialogending storyending dialogroute storyroute dialogpath storypath
        dialogflow storyflow dialoggraph storygraph dialogscript storyscript dialogmanager storymanager
        dialogcontroller storycontroller dialogsystem storysystem narrativedirector conversationmanager""".split()),
}

# 引擎基础字段 / 引用分量：始终排除（每个对象都有，属管线而非游戏参数）
BASE_BLOCK = {"gameobject", "enabled", "script", "name", "fileid", "pathid"}
# 管线叶子（哈希/GUID/实例ID/UnityEvent 回调等，非游戏参数）
PLUMB_SUBSTR = ("hashcode", "guid", "instanceid", "assemblytypename", "methodname", "callstate")

# 引擎 / UI / 渲染组件类名：整类跳过（其字段属界面管线，非游戏玩法参数）
ENGINE_CLASS_BLOCK = {
    # Unity UI
    "Image", "RawImage", "Text", "Graphic", "Mask", "RectMask2D", "CanvasGroup", "CanvasScaler",
    "GraphicRaycaster", "AspectRatioFitter", "ContentSizeFitter", "LayoutElement",
    "HorizontalLayoutGroup", "VerticalLayoutGroup", "GridLayoutGroup", "ScrollRect", "Scrollbar",
    "Slider", "Toggle", "Button", "Dropdown", "InputField", "Selectable", "EventTrigger",
    "HorizontalOrVerticalLayoutGroup", "LayoutGroup", "BaseMeshEffect", "Shadow", "Outline",
    "PositionAsUV1", "CanvasRenderer", "RectTransform", "Canvas",
    # TextMeshPro
    "TextMeshProUGUI", "TMP_Text", "TMP_SubMeshUI", "TMP_InputField", "TMP_FontAsset",
    "TMP_SpriteAsset", "TMP_Dropdown", "TMP_Scrollbar", "TMP_SelectionCaret", "MaterialReference",
    # Spine 渲染
    "SkeletonMecanim", "SkeletonGraphic", "SpineSkeletonGraphic", "SkeletonDataAsset",
    "SpineAtlasAsset", "SkeletonRenderer", "SkeletonAnimation", "BoneFollower", "PointFollower",
    "SlotFollower", "SkeletonUtility", "BoundingBoxFollower",
    # 常见 UI 资源 / 适配
    "SoftMask", "SoftMaskable", "NonDrawGraphic", "UIParticle", "EasyLayout", "ScaleFitter",
    "SafeAreaApplier", "ImageAdvanced", "ZoomableImage", "FullScreenImage", "ResizeListener",
    "SetCanvasBounds", "AspectRatioEnablerForPlatform", "GameGraphicRaycaster", "CustomSlider",
    "UIRoot", "UIGrid", "UITable", "UIPanel", "UIWidget", "UISprite", "UILabel", "UITexture",
    "UIAnchor", "UIStretch", "UISlicedSprite", "UITiledSprite", "UIFilledSprite",
    # 输入 / 事件系统
    "EventSystem", "StandaloneInputModule", "TouchInputModule", "BaseInputModule", "PointerInputModule",
    "PhysicsRaycaster", "Physics2DRaycaster", "LeanTouch", "LeanSelectable", "LeanGraphic", "LeanDrag",
    "LeanSwipe", "LeanTwist", "LeanPinch", "LeanScreenQuery", "LeanFinger", "LeanCommon", "LeanPlane",
    # 布料 / 物理模拟内部数据（逐顶点系数，非可调玩法参数）
    "ClothData", "Cloth", "SkinnedCloth",
    # Final IK / 骨骼求解
    "BipedIK", "LookAtIK", "GrounderBipedIK", "GrounderFBBIK", "GrounderQuadruped", "FullBodyBipedIK",
    "AimIK", "CCDIK", "FABRIK", "FABRIKRoot", "LimbIK", "TrigonometricIK", "GenericIK", "VRIK", "VRIKRoot",
    "RotationLimit", "RotationLimitAngle", "RotationLimitHinge", "RotationLimitSpline", "AimController",
    "HitReaction", "HitReactionVRIK", "Inertia", "OffsetModifier", "OffsetPose", "PelvisOffset",
    "Amplifier", "Twirl", "FingerBender", "HandPoser", "GenericPoser", "Poser", "Pose",
    # HDRP / URP / 渲染
    "HDAdditionalCameraData", "HDAdditionalLightData", "HDAdditionalReflectionData", "HDAdditionalSkyData",
    "HDAdditionalEnvData", "HDProbe", "PlanarReflectionProbe", "ReflectionProbe", "HDSceneSettings",
    "SkySettings", "HDRPSkySettings", "PhysicallyBasedSky", "GradientSky", "Volume", "VolumeProfile",
    "Bloom", "Vignette", "DepthOfField", "MotionBlur", "ColorAdjustments", "Tonemapping", "WhiteBalance",
    "LiftGammaGain", "ShadowsMidtonesHighlights", "SplitToning", "ColorCurves", "ChannelMixer",
    "FilmGrain", "LensDistortion", "ChromaticAberration", "PaniniProjection", "ScreenSpaceAmbientOcclusion",
    "ScreenSpaceReflections", "Exposure", "Fog", "AmbientOcclusion", "IndirectLightingController",
    "ContactShadows", "SubsurfaceScattering", "Transmission", "Refraction", "Compositor", "ColorLookup",
    "TextMeshPro", "TMP_SpriteAnimator", "VertexColor", "UiParticles",
    # Timeline / Playables
    "TimelineAsset", "AnimationTrack", "AudioTrack", "ControlTrack", "ActivationTrack", "PlayableTrack",
    "GroupTrack", "SignalTrack", "MarkerTrack", "AnimationPlayableAsset", "ControlPlayableAsset",
    "ActivationPlayableAsset", "AudioPlayableAsset", "PlayableMachine", "PlayableDirector", "TimelineClip",
}

# 引擎类名前缀（整族跳过：Cinemachine 相机、Magica 布料、HDRP 附加数据、Timeline 轨道等）
ENGINE_CLASS_PREFIXES = ("Cinemachine", "Magica", "HDAdditional", "UnityEngine.Rendering", "TMPro.",
                         "TLP_", "WaterSystem", "LensFlare", "DynamicBone", "VRMSpring", "UniVRM",
                         "KWS_", "HDRenderPipeline", "CustomPass", "ShorelineWaves", "WaterSurface")
# 引擎类名后缀（Timeline 轨道/片段/Playable 资产）
ENGINE_CLASS_SUFFIXES = ("Track", "Clip", "PlayableAsset", "Marker")


def is_engine_class(cls: str) -> bool:
    return (cls in ENGINE_CLASS_BLOCK or cls.startswith(ENGINE_CLASS_PREFIXES)
            or cls.endswith(ENGINE_CLASS_SUFFIXES))


def _is_plumbing(low: str) -> bool:
    return low in BASE_BLOCK or any(s in low for s in PLUMB_SUBSTR)


def _in(w: str, s: set) -> bool:
    """词命中（含常见复数还原：skills→skill、abilities→ability）。"""
    if w in s:
        return True
    if len(w) > 3 and w.endswith("ies") and (w[:-3] + "y") in s:
        return True
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss") and w[:-1] in s:
        return True
    if len(w) > 3 and w.endswith("es") and w[:-2] in s:
        return True
    return False


def categorize_field(path: str, ftype: str = "") -> str | None:
    """返回关键参数类别 key；非游戏关键参数返回 None。"""
    leaf = _leaf(path)
    low = re.sub(r"^m_", "", leaf.lower()).lstrip("_")
    if _is_plumbing(low):
        return None
    words = _words(leaf)
    matched = {cat for w in words for cat in CATEGORY_PRIORITY if _in(w, CATEGORY_WORDS[cat])}
    if matched:
        return next(c for c in CATEGORY_PRIORITY if c in matched)
    # 自定义布尔标记兜底归入状态标记（排除已知引擎字段）
    if ftype == "bool" and low not in UNITY_FIELDS and low not in COLOR_COMPONENTS:
        return "state_flag"
    return None


# ---------------- 重点关注概念（用户特别关注，优先聚合展示） ----------------
# 顺序即优先级：越靠前越具体
PRIORITY_CONCEPTS = [
    ("技能冷却", set("""cooldown cd cooltime recharge recast gcd globalcooldown cdr haste cooldownleft
        cooldownremaining cooldownrate cooldownreduction skillcooldown abilitycooldown spellcooldown
        cooldowntime cdtime recasttime rechargetime""".split())),
    ("已解锁技能", set("""skill skills ability abilities spell spells talent talents perk perks skilltree
        talenttree skilllist abilitylist learned mastered skillunlocked unlockedskills skilllevel skillrank
        abilitylevel spelllevel skillupgrade abilityupgrade""".split())),
    ("对话进度", set("""dialog dialogue dialogues conversation conversations talk talks speech narrative
        narration story plot dialogueid dialogueindex dialogueprogress dialoguestage conversationid talkid
        storyprogress plotflag narrativeflag dialoguenode branch choice ending cutscene cinematic ink yarn twine
        renpy dialoguetree storyline dialogueline voiceline dialogtext storytext dialogdata storydata dialogconfig
        storyconfig dialogvariable storyvariable dialogflag storyflag dialogcondition storycondition dialogtrigger
        storytrigger dialogsequence storysequence dialogbranch storybranch dialogchoice storychoice dialogending
        storyending dialogroute storyroute dialogflow storyflow dialogscript storyscript dialogmanager
        storymanager narrativedirector conversationmanager""".split())),
    ("任务标记", set("""quest quests mission missions task tasks objective objectives bounty contract questflag
        queststatus queststage queststep questcomplete missionstatus taskflag objectivecomplete questid missionid
        questlog questline mainquest sidequest dailyquest weeklyquest eventquest storyquest questprogress
        questrequirement missionobjective taskcomplete""".split())),
    ("经验", set("""exp experience xp exppoints expamount exptolevel nextlevel skillpoint skillpoints talentpoint
        talentpoints ap abilitypoint expgain expreward exppercent exprate expbonus expmultiplier expvalue
        currentexp totalexprequired""".split())),
    ("等级", set("""level lv lvl levels playerlevel characterlevel accountlevel rank tier grade prestige levelup
        maxlevel currentlevel levelrequirement levelprogress levelcap baselv targetlevel enemylevel bosslv
        itemlevel gearlevel weaponlevel skilllevel""".split())),
    ("货币", set("""gold coin coins money currency cash gem gems diamond diamonds jewel jewels credit credits
        token tokens wallet purse balance funds bucks dollars yuan rmb treasure riches wealth goldamount
        coincount currencyamount cashbalance gemcount diamondcount softcurrency hardcurrency premiumcurrency
        freecurrency paidcurrency""".split())),
    ("物品列表", set("""item items inventory bag backpack pouch slot slots equip equipment gear owned owneditems
        itemlist itemids inventorylist inventoryitems loot collectible consumable potion material materials
        resource resources craft recipe stash storage crate pack outfit costume skin cosmetic itemcount
        itemdata iteminfo itementry itemrecord itemslot equipmentlist gearlist ownedlist possessionlist
        carrieditems storeditems backpackitems""".split())),
]


# ---------------- 资源名中文释义（角色部件 / 材质 / 贴图） ----------------
# 部件、材质、贴图的名字常是英文、拼音或缩写混写（qunzi / Skirt / NSH_Hair_White /
# Body_XW_Eyelashes_BaseMap）。这里按命名习惯拆词、去噪声词后逐词查表；
# 表里没有的英文词退到 ENDICT，仍未命中的交给上层用已有在线翻译兜底（backend/translate.py）。

NAME_TERMS = {
    # 身体
    "body": "身体", "head": "头部", "hair": "头发", "hairdec": "发饰", "face": "脸",
    "eyelash": "睫毛", "eyelashes": "睫毛", "eyebrow": "眉毛", "eyes": "眼睛", "eye": "眼睛",
    "mouth": "嘴", "lip": "嘴唇", "lips": "嘴唇", "teeth": "牙齿", "tooth": "牙齿", "tongue": "舌头",
    "ear": "耳朵", "ears": "耳朵", "nose": "鼻子", "neck": "颈部", "shoulder": "肩膀",
    "chest": "胸部", "breast": "胸部", "breasts": "胸部", "belly": "腹部", "waist": "腰",
    "butt": "臀部", "buttocks": "臀部", "hip": "胯部", "thigh": "大腿", "leg": "腿", "legs": "腿",
    "knee": "膝盖", "calf": "小腿", "foot": "脚", "feet": "脚", "toe": "脚趾",
    "arm": "手臂", "arms": "手臂", "hand": "手", "hands": "手", "finger": "手指", "fingers": "手指",
    "nail": "指甲", "skin": "皮肤", "torso": "躯干", "back": "背部", "spine": "脊柱",
    "pelvis": "骨盆", "vagina": "私处", "nipple": "乳尖", "areola": "乳晕", "pubic": "阴部",
    "anus": "后庭", "muscle": "肌肉", "bone": "骨骼", "skeleton": "骨架", "joint": "关节",
    # 服装 / 饰品
    "cloth": "布料", "skirt": "裙子", "dress": "连衣裙", "shirt": "衬衫", "top": "上衣",
    "coat": "外套", "jacket": "外套", "pants": "裤子", "trouser": "长裤", "trousers": "长裤",
    "shorts": "短裤", "sock": "袜子", "socks": "袜子", "stocking": "丝袜", "stockings": "丝袜",
    "shoe": "鞋", "shoes": "鞋", "boot": "靴子", "boots": "靴子", "glove": "手套", "gloves": "手套",
    "hat": "帽子", "cap": "帽子", "hairpin": "发夹", "ribbon": "丝带", "bow": "蝴蝶结",
    "belt": "腰带", "bra": "胸罩", "underwear": "内衣", "panties": "内裤", "lingerie": "内衣",
    "swimsuit": "泳装", "uniform": "制服", "cape": "披风", "scarf": "围巾", "veil": "面纱",
    "earring": "耳环", "earrings": "耳环", "necklace": "项链", "bracelet": "手链", "ring": "戒指",
    "accessory": "饰品", "accessories": "饰品", "ornament": "装饰", "ornaments": "装饰",
    "jewelry": "首饰", "glasses": "眼镜", "mask": "面罩", "wing": "翅膀", "wings": "翅膀",
    "tail": "尾巴", "horn": "角", "weapon": "武器", "sword": "剑",
    # 材质 / 贴图
    "base": "底色", "basemap": "底色贴图", "basecolor": "底色", "albedo": "底色", "diffuse": "漫反射",
    "map": "贴图", "texture": "贴图", "tex": "贴图", "normal": "法线", "specular": "高光",
    "gloss": "光泽", "roughness": "粗糙度", "metallic": "金属度", "metal": "金属",
    "emission": "自发光", "emissive": "自发光", "alpha": "透明", "opacity": "不透明度",
    "height": "高度", "bump": "凹凸", "occlusion": "环境光遮蔽",
    "leather": "皮革", "silk": "丝绸", "lace": "蕾丝", "latex": "乳胶", "fabric": "织物",
    "fur": "毛皮", "velvet": "天鹅绒", "denim": "牛仔", "cotton": "棉",
    # 颜色
    "white": "白色", "black": "黑色", "red": "红色", "blue": "蓝色", "green": "绿色",
    "yellow": "黄色", "pink": "粉色", "purple": "紫色", "gold": "金色", "silver": "银色",
    "gray": "灰色", "grey": "灰色", "brown": "棕色", "orange": "橙色",
    # 版本 / 修饰
    "simple": "简版", "basic": "基础", "default": "默认", "old": "旧",
    "long": "长", "short": "短", "big": "大", "small": "小", "thin": "薄", "thick": "厚",
    "wet": "湿身", "nude": "裸", "sexy": "性感", "dec": "装饰", "deco": "装饰",
    # 尺寸档位 / 画质资源（HDRP、后处理、噪声贴图等常见命名）
    "medium": "中等", "large": "大", "mediumhigh": "中高", "extralarge": "超大",
    "gradient": "渐变", "gradation": "渐变", "ramp": "渐变条", "curve": "曲线",
    "ranking": "排序", "ranked": "排序", "scramble": "加扰", "scrambled": "加扰",
    "scrambling": "加扰", "owen": "欧文", "sobol": "索博尔", "halton": "霍尔顿",
    "spp": "采样", "sample": "采样", "samples": "采样", "viewer": "查看器",
    "profile": "配置", "lookup": "查找", "depth": "深度",
    "exposure": "曝光", "bloom": "泛光", "vignette": "暗角", "tonemap": "色调映射",
    "antialias": "抗锯齿", "anti": "抗", "alias": "锯齿", "quality": "画质",
    "checker": "棋盘格", "checkerboard": "棋盘格", "sprite": "精灵图", "sprites": "精灵图",
    "word": "文字", "words": "文字", "traditional": "繁体", "simplified": "简体",
    # ---- 动画 / 动作（通用动词表，跨游戏适用）----
    "idle": "待机", "stand": "站立", "sit": "坐下", "lay": "躺下", "lie": "躺下",
    "sleep": "睡觉", "wake": "醒来", "walk": "行走", "run": "奔跑", "jog": "慢跑",
    "sprint": "冲刺", "step": "步伐", "move": "移动", "turn": "转身", "jump": "跳跃",
    "fall": "跌倒", "land": "落地", "crouch": "蹲下", "dodge": "闪避", "roll": "翻滚",
    "attack": "攻击", "hit": "受击", "hurt": "受伤", "damage": "伤害", "die": "死亡",
    "death": "死亡", "dead": "死亡", "revive": "复活", "cast": "施法", "skill": "技能",
    "spell": "法术", "combo": "连击", "block": "格挡", "parry": "招架", "aim": "瞄准",
    "shoot": "射击", "throw": "投掷", "reload": "装弹", "equip": "装备", "unequip": "卸下",
    "wave": "挥手", "clap": "鼓掌", "dance": "舞蹈", "hug": "拥抱", "embrace": "拥抱",
    "kiss": "亲吻", "lick": "舔", "suck": "吸吮", "rub": "摩擦", "ride": "骑乘",
    "talk": "交谈", "speak": "说话", "say": "说话", "listen": "倾听", "shout": "呼喊",
    "laugh": "笑", "cry": "哭", "smile": "微笑", "angry": "生气", "sad": "难过",
    "happy": "开心", "love": "爱意", "shy": "害羞", "tease": "挑逗", "touch": "触摸",
    "caress": "抚摸", "strip": "脱衣", "dress": "穿衣", "undress": "脱衣", "wear": "穿上",
    "enter": "进入", "exit": "离开", "start": "开始", "begin": "开始", "end": "结束",
    "finish": "结束", "loop": "循环", "once": "单次", "hold": "保持", "pose": "姿势",
    "open": "打开", "close": "关闭", "up": "上", "down": "下", "left": "左", "right": "右",
    "fast": "快速", "quick": "快速", "slow": "缓慢", "normal": "普通", "add": "附加",
    "layer": "叠加", "blend": "混合", "transition": "过渡", "motion": "动作",
    "idleloop": "待机循环", "walkloop": "行走循环", "runloop": "奔跑循环",
    "expression": "表情", "emote": "表情", "gesture": "手势", "footstep": "脚步",
    "breathing": "呼吸", "heartbeat": "心跳", "main": "主",
    # 常见介词 / 方位词（动画名里很常见，如 Over_In_Loop）
    "in": "进入", "out": "离开", "over": "结束", "under": "下方", "on": "开启",
    "off": "关闭", "to": "至", "from": "自", "with": "与", "and": "和",
    # 常见拼写偏差
    "scence": "场景", "sence": "场景", "terrian": "地形", "charater": "角色",
    "aniamtion": "动画", "animtion": "动画", "textrue": "贴图", "mateiral": "材质",
    # ---- 音频 ----
    "bgm": "背景音乐", "music": "音乐", "song": "歌曲", "sfx": "音效", "se": "音效",
    "sound": "声音", "audio": "音频", "voice": "语音", "cv": "配音", "vocal": "人声",
    "ambient": "环境音", "ambience": "环境音", "breath": "呼吸", "gasp": "喘息",
    "sigh": "叹息", "moan": "呻吟", "pant": "喘息", "groan": "呻吟", "whisper": "低语",
    # ---- 场景 / 环境 ----
    "scene": "场景", "level": "关卡", "map": "地图", "terrain": "地形", "ground": "地面",
    "floor": "地板", "wall": "墙", "ceiling": "天花板", "door": "门", "window": "窗户",
    "house": "房屋", "building": "建筑", "room": "房间", "bed": "床", "chair": "椅子",
    "table": "桌子", "desk": "书桌", "sofa": "沙发", "mirror": "镜子", "lamp": "灯",
    "light": "灯光", "sun": "太阳", "moon": "月亮", "sky": "天空", "skybox": "天空盒",
    "cloud": "云", "tree": "树", "grass": "草", "flower": "花", "rock": "石头",
    "stone": "石头", "water": "水", "river": "河", "sea": "海", "ocean": "海",
    "sand": "沙", "snow": "雪", "rain": "雨", "wind": "风", "fire": "火", "smoke": "烟",
    "dust": "尘土", "plant": "植物", "leaf": "叶子", "wood": "木头", "stairs": "楼梯",
    "bridge": "桥", "road": "道路", "path": "小径", "garden": "庭院", "pool": "水池",
    # ---- 特效 ----
    "fx": "特效", "effect": "特效", "particle": "粒子", "trail": "拖尾", "glow": "光晕",
    "flash": "闪光", "spark": "火花", "explosion": "爆炸", "magic": "魔法", "aura": "光环",
    "shadow": "阴影", "beam": "光束", "smoke2": "烟雾",
    # ---- UI ----
    "ui": "界面", "icon": "图标", "button": "按钮", "btn": "按钮", "panel": "面板",
    "frame": "边框", "bar": "条", "slider": "滑块", "toggle": "开关", "menu": "菜单",
    "hud": "抬头显示", "font": "字体", "sprite": "精灵图", "atlas": "图集",
    "background": "背景", "bg": "背景", "logo": "标志", "cursor": "光标",
    # ---- 玩法 / 内容 ----
    "item": "物品", "armor": "护甲", "potion": "药水", "coin": "金币",
    "gem": "宝石", "chest": "宝箱", "quest": "任务",
    "mission": "任务", "dialog": "对话", "dialogue": "对话", "story": "剧情",
    "tip": "提示", "tutorial": "教程", "enemy": "敌人", "boss": "首领", "player": "玩家",
    "hero": "英雄", "girl": "女孩", "boy": "男孩", "woman": "女人", "man": "男人",
    "female": "女性", "male": "男性", "character": "角色", "char": "角色",
    "model": "模型", "animation": "动画", "clip": "片段",
    # ---- 着色器 / 渲染 ----
    "shader": "着色器", "lit": "光照", "unlit": "无光照", "transparent": "透明",
    "opaque": "不透明", "outline": "描边", "rim": "边缘光", "toon": "卡通",
    "matcap": "材质球贴图",
    # ---- 画质 / 规格 ----
    "low": "低", "high": "高", "mid": "中", "ultra": "极高", "quality": "画质",
    "mobile": "移动端", "pc": "电脑端",
}

# 拼音（多为小写无音调）：qunzi / shenti / shipin 这类名字按中文表意
NAME_PINYIN = {
    "qunzi": "裙子", "shenti": "身体", "shipin": "饰品", "toufa": "头发", "jiemao": "睫毛",
    "meimao": "眉毛", "yanjing": "眼睛", "bizi": "鼻子", "zuiba": "嘴巴", "erduo": "耳朵",
    "lian": "脸", "lianbu": "脸部", "tou": "头", "naodai": "脑袋", "jingbu": "颈部",
    "jianbang": "肩膀", "xiongbu": "胸部", "xiong": "胸", "yao": "腰", "fubu": "腹部",
    "pigu": "屁股", "piigu": "屁股", "tunbu": "臀部", "datui": "大腿", "xiaotui": "小腿",
    "tui": "腿", "jiao": "脚", "jiaozhi": "脚趾", "shou": "手", "shouzhi": "手指",
    "gebo": "胳膊", "shoubi": "手臂", "zhijia": "指甲",
    "yifu": "衣服", "shangyi": "上衣", "kuzi": "裤子", "duanku": "短裤", "qun": "裙", "banqun": "半身裙",
    "duanqun": "短裙", "changqun": "长裙", "diaodai": "吊带", "beixin": "背心", "yaobu": "腰部",
    "xiongzhao": "胸罩",
    "lianyiqun": "连衣裙", "waitao": "外套", "chenshan": "衬衫", "maoyi": "毛衣",
    "neiyi": "内衣", "neiku": "内裤", "wazi": "袜子", "sipa": "丝袜", "siwa": "丝袜",
    "xiezi": "鞋子", "gaogenxie": "高跟鞋", "tuoxie": "拖鞋", "changxue": "长靴",
    "maozi": "帽子", "shoutao": "手套", "weijin": "围巾", "yaodai": "腰带",
    "shoushi": "首饰", "xianglian": "项链", "erhuan": "耳环", "jiezhi": "戒指",
    "peishi": "配饰", "zhuangshi": "装饰", "taozhuang": "套装",
    "wudao": "舞蹈", "shencai": "身材", "biaoqing": "表情", "hudun": "护盾",
    "kouqiang": "口腔", "yachi": "牙齿", "shetou": "舌头", "xie": "鞋", "dandu": "吊带",
    "shuiche": "水车", "yundong": "运动", "zhuangbei": "装备", "wupin": "物品",
    # ---- 动画 / 动作 ----
    "dongzuo": "动作", "donghua": "动画", "tiaowu": "舞蹈",
    "zou": "行走", "zoulu": "走路", "pao": "奔跑", "benpao": "奔跑", "tiao": "跳跃",
    "zhan": "站立", "zhanli": "站立", "zuo": "坐下", "tang": "躺下", "shuijiao": "睡觉",
    "da": "打", "gongji": "攻击", "jineng": "技能", "shifa": "施法",
    "yongbao": "拥抱", "qinwen": "亲吻", "shuohua": "说话", "duihua": "对话",
    "xiao": "笑", "ku": "哭", "shengqi": "生气", "nanguo": "难过", "kaixin": "开心",
    "haixiu": "害羞", "tiaodou": "挑逗", "fumo": "抚摸", "chumo": "触摸",
    "tuoyi": "脱衣", "chuanyi": "穿衣", "jinru": "进入", "likai": "离开",
    "kaishi": "开始", "jieshu": "结束", "xunhuan": "循环", "danci": "单次",
    "baochi": "保持", "dakai": "打开", "guanbi": "关闭", "zhuanshen": "转身",
    "kuaisu": "快速", "huancai": "缓慢", "putong": "普通", "zishi": "姿势",
    "luoti": "裸体", "quanluo": "全裸", "banluo": "半裸", "chiluo": "裸露",
    "tangxia": "躺下", "tangzhe": "躺着", "wo": "卧", "wozhe": "卧姿", "gui": "跪",
    "guizhe": "跪姿", "pa": "趴", "pazhe": "趴着", "zhanqi": "站起", "zuoxia": "坐下",
    "qianjin": "前进", "houtui": "后退", "yidong": "移动", "zhuandong": "转动",
    "taiqi": "抬起", "fangxia": "放下", "jubei": "举杯",
    "nan": "男", "nv": "女", "xingbie": "性别",
    "zhujue": "主角", "nanzhujue": "男主角", "nvzhujue": "女主角",
    "wunv": "舞女", "nvwang": "女王", "qinshi": "琴师", "shinv": "侍女",
    "nanxing": "男性", "nvxing": "女性", "renlei": "人类",
    # ---- 音频 ----
    "yinyue": "音乐", "yinxiao": "音效", "shengyin": "声音", "peiyin": "配音",
    "huxi": "呼吸", "chuancqi": "喘息",
    # ---- 场景 / 环境 ----
    "changjing": "场景", "guanqia": "关卡", "ditu": "地图", "dixing": "地形",
    "dimian": "地面", "diban": "地板", "qiang": "墙", "men": "门", "chuanghu": "窗户",
    "fangzi": "房子", "jianzhu": "建筑", "fangjian": "房间", "chuang": "床",
    "yizi": "椅子", "zhuozi": "桌子", "shafa": "沙发", "jingzi": "镜子",
    "dengguang": "灯光", "deng": "灯", "taiyang": "太阳", "yueliang": "月亮",
    "tiankong": "天空", "yun": "云", "shu": "树", "cao": "草", "hua": "花",
    "shitou": "石头", "shui": "水", "he": "河", "hai": "海", "xue": "雪",
    "yu": "雨", "feng": "风", "huo": "火", "yan": "烟", "shafa": "沙发",
    # ---- 特效 / UI ----
    "texiao": "特效", "lizi": "粒子", "guangyun": "光晕", "shanshuo": "闪光",
    "baozha": "爆炸", "mofa": "魔法", "yinying": "阴影",
    "jiemian": "界面", "tubiao": "图标", "anniu": "按钮", "mianban": "面板",
    "caidan": "菜单", "ziti": "字体", "beijing": "背景",
    # ---- 玩法 / 内容 ----
    "yaoshui": "药水", "jinbi": "金币", "baoshi": "宝石", "yaoshi": "钥匙",
    "baoxiang": "宝箱", "renwu": "任务", "juqing": "剧情", "tishi": "提示",
    "juese": "角色", "moxing": "模型", "pianduan": "片段",
}

NAME_NOISE = {
    "nw", "xw", "n", "x", "w", "s", "l", "m", "v", "sp", "sps", "nsp", "hdrp", "urp",
    "lod", "lod0", "lod1", "lod2", "lod3", "mesh", "mat", "material", "materials", "obj",
    "object", "asset", "prefab", "var", "variant", "copy", "share", "shared", "col",
    "collision", "physics", "render", "renderer", "skinned", "static", "dynamic",
    "nsh", "npc", "std", "hq", "lq", "hd", "sd", "tmp", "temp", "test",
    "new", "new2", "new3", "v2", "v3", "diao", "yc", "mm", "kk",
}

# 拆开后会变味的复合词：拆词前先把它们并回一个词元
_NAME_PAIRS = {("hair", "dec"): "hairdec", ("hair", "deco"): "hairdec",
               ("base", "map"): "basemap", ("base", "color"): "basecolor",
               ("mask", "map"): "maskmap", ("normal", "map"): "normalmap"}

_COLOR_TERMS = {"白色", "黑色", "红色", "蓝色", "绿色", "黄色", "粉色", "紫色",
                "金色", "银色", "灰色", "棕色", "橙色"}


def _name_tokens(name: str) -> list:
    """资源名 → 待释义词元：去 CAB id / 扩展名 / 数字后缀 / 噪声词。"""
    n = (name or "").strip()
    n = re.sub(r"^CAB-[0-9a-fA-F]+:", "", n)
    n = re.sub(r"\.(png|jpg|jpeg|tga|psd|mat|asset|prefab|mesh|anim|json|dat)$", "", n, flags=re.I)
    n = re.sub(r"\.\d+$", "", n)          # UDIM / 重名后缀 .1001
    out = []
    toks = _words(n)
    i = 0
    while i < len(toks):   # 把 Hair+Dec 这类复合词并回来，避免逐词直译走味
        pair = _NAME_PAIRS.get((toks[i], toks[i + 1])) if i + 1 < len(toks) else None
        if pair:
            toks[i:i + 2] = [pair]
        i += 1
    for t in toks:
        t = re.sub(r"\d+$", "", t)        # New2 / LOD0
        t = re.sub(r"^\d+", "", t)
        if not t or t in NAME_NOISE:
            continue
        if len(t) == 1 and t.isalpha():   # C_Hero_7 这类前缀字母，无实义
            continue
        out.append(t)
    return out


def _term_zh(w: str) -> str:
    """单个词元 → 中文；未命中返回空串（英文单词用 ENDICT 兜底）。"""
    zh = NAME_TERMS.get(w) or NAME_PINYIN.get(w)
    if zh:
        return zh
    for table in (TECH_WORDS, KEYWORDS, ENDICT):
        zh = _lookup(w, table)
        if zh:
            return zh
    return ""


_EXPLAIN_CACHE: dict = {}


def explain_asset(name: str) -> dict:
    """资源名（部件 / 材质 / 贴图 / 动画 / 音频 / 场景 / UI…）→ 中文释义：{name, zh, exact}。

    逐词查表后拼成短语（颜色词前置，如 Hair_White → 白色头发）；
    拼音名（qunzi）和英文名（Skirt）都能识别，缩略词 / 项目私有词会被跳过。
    结果按原名缓存，批量列表（几百上千条）不重复拆词。
    """
    raw = (name or "").strip()
    hit = _EXPLAIN_CACHE.get(raw)
    if hit is not None:
        return hit
    if not raw:
        return {"name": "", "zh": "", "exact": False}
    if re.search(r"[\u4e00-\u9fff]", raw):
        res = {"name": raw, "zh": raw, "exact": True}
        _EXPLAIN_CACHE[raw] = res
        return res
    colors, parts = [], []
    for t in _name_tokens(raw):
        zh = _term_zh(t)
        if not zh:
            continue
        if zh in _COLOR_TERMS:
            if zh not in colors:
                colors.append(zh)
        elif zh not in parts:
            parts.append(zh)
    zh = "".join(colors + parts)
    # 词序 / 冗余修正：贴图+底色 → 底色贴图；「头发发饰」只留发饰；裸法线补全为法线贴图
    zh = zh.replace("贴图底色", "底色贴图").replace("头发发饰", "发饰")
    zh = zh.replace("灯光饼干", "灯光遮罩").replace("饼干灯光", "灯光遮罩")
    if zh.endswith("主") and len(zh) > 1:   # bgm_main → 主背景音乐
        zh = "主" + zh[:-1]
    for act in ("行走", "奔跑", "待机", "移动", "攻击", "跳跃"):
        zh = zh.replace(act + "快速", "快速" + act).replace(act + "缓慢", "缓慢" + act)
    for suf, full in (("法线", "法线贴图"), ("遮罩", "遮罩贴图"), ("高光", "高光贴图")):
        if zh.endswith(suf):
            zh += "贴图"
    if len(zh) > 24:
        zh = zh[:24]
    res = {"name": raw, "zh": zh, "exact": bool(zh)}
    if len(_EXPLAIN_CACHE) > 30000:
        _EXPLAIN_CACHE.clear()
    _EXPLAIN_CACHE[raw] = res
    return res


def priority_concept(path: str, ftype: str = "") -> str | None:
    """返回重点关注概念中文名；非重点返回 None。"""
    leaf = _leaf(path)
    low = re.sub(r"^m_", "", leaf.lower()).lstrip("_")
    if _is_plumbing(low):
        return None
    words = _words(leaf)
    for concept, ws in PRIORITY_CONCEPTS:
        if any(_in(w, ws) for w in words):
            return concept
    return None