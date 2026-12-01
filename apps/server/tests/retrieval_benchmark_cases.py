"""固定检索案例。同一批记忆在优化前后都用这 100 组问题衡量。"""

CORPUS: dict[str, str] = {
    "walnut_name": "用户家的猫叫核桃",
    "walnut_window": "今天下午核桃一直趴在窗台上看云",
    "walnut_clingy": "核桃比以前更黏人，用户一坐下它就过来",
    "walnut_food": "核桃早上吃了鱼罐头",
    "walnut_yesterday": "昨天核桃在沙发上睡了一下午",
    "walnut_night": "核桃晚上会跳到床上",
    "walnut_arrive": "核桃是去年秋天到家里的",
    "user_clouds": "用户今天下午看了会儿云，没干别的事",
    "user_tired": "用户今天在家躺了一天，感到有点累",
    "user_horror": "用户觉得恐怖片最有意思",
    "user_tea": "用户喜欢喝茶，不喜欢太甜的饮料",
    "user_noodles": "用户今天想吃面条",
    "user_run": "用户每周三晚上跑步",
    "user_mom_city": "用户的妈妈住在成都",
    "mom_fish": "妈妈上周来的时候做了红烧鱼",
    "lin_comedy": "朋友林晓喜欢看喜剧",
    "lin_movie": "林晓上周约用户去看了一部喜剧",
    "dou_name": "邻居家的狗叫豆豆",
    "dou_ball": "今天下午豆豆在楼下追球",
    "dou_sleep": "豆豆昨天在门口睡了一下午",
    "user_book": "用户上个月读完了一本推理小说",
    "user_overtime": "用户今天下午在家加班改方案",
    "user_coffee": "用户今天早上喝了咖啡",
    "sister_name": "用户的妹妹叫小满",
    "sister_exam": "小满这学期在准备考试",
    "sister_cloud": "小满昨天下午也在窗边看云",
    "user_cilantro": "用户不吃香菜",
    "user_hangzhou": "用户以前住在杭州",
    "user_shanghai": "用户现在住在上海",
    "plant_water": "窗台上的绿萝上周浇过水",
    "rain": "今天下午下过一阵雨",
    "meeting": "用户昨天上午开了两个会",
    "bugs": "用户怕虫子，见到会躲开",
    "slow_movie": "用户说慢节奏剧情片容易让自己走神",
    "suzhou": "用户上周去了一趟苏州",
    "suzhou_food": "在苏州吃了面条和桂花糕",
    "puzzle": "用户偶尔玩解谜游戏",
    "sleep_late": "用户最近经常一点以后才睡",
    "user_music": "用户通勤时听慢歌",
    "brother": "用户的哥哥住在杭州",
}

# kind, query, top1, recall, forbid, context
_Case = tuple[str, str, str | None, tuple[str, ...], tuple[str, ...], tuple[str, ...]]

_SINGLE: list[_Case] = [
    ("single", "我家猫叫什么名字", "walnut_name", ("walnut_name",), ("dou_name", "sister_name"), ()),
    ("single", "邻居家的狗叫什么", "dou_name", ("dou_name",), ("walnut_name",), ()),
    ("single", "妹妹叫什么名字", "sister_name", ("sister_name",), ("walnut_name", "dou_name"), ()),
    ("single", "用户喜欢喝什么", "user_tea", ("user_tea",), ("user_noodles",), ()),
    ("single", "用户觉得哪类电影最有意思", "user_horror", ("user_horror",), ("lin_comedy", "slow_movie"), ()),
    ("single", "妈妈住在哪里", "user_mom_city", ("user_mom_city",), ("brother", "user_shanghai"), ()),
    ("single", "用户现在住在哪里", "user_shanghai", ("user_shanghai",), ("user_hangzhou", "brother"), ()),
    ("single", "用户怕什么", "bugs", ("bugs",), ("user_horror",), ()),
    ("single", "用户不吃什么", "user_cilantro", ("user_cilantro",), ("user_noodles", "walnut_food"), ()),
    ("single", "核桃是什么时候来的", "walnut_arrive", ("walnut_arrive",), ("walnut_window",), ()),
    ("single", "用户通勤时听什么", "user_music", ("user_music",), ("slow_movie",), ()),
    ("single", "哥哥住在哪里", "brother", ("brother",), ("user_mom_city", "user_shanghai"), ()),
    ("single", "林晓喜欢看什么", "lin_comedy", ("lin_comedy",), ("user_horror", "slow_movie"), ()),
    ("single", "用户每周什么时候跑步", "user_run", ("user_run",), ("sleep_late",), ()),
    ("single", "绿萝什么时候浇过水", "plant_water", ("plant_water",), ("walnut_window", "rain"), ()),
]

_COMPOUND: list[_Case] = [
    ("compound", "你还记得我家猫叫什么，它下午在做什么吗", None, ("walnut_name", "walnut_window"), ("user_clouds", "dou_ball"), ()),
    ("compound", "用户现在住哪，以前住哪", None, ("user_shanghai", "user_hangzhou"), ("brother", "user_mom_city"), ()),
    ("compound", "妹妹叫什么，她在忙什么", None, ("sister_name", "sister_exam"), ("walnut_name",), ()),
    ("compound", "狗叫什么，它昨天在干什么", None, ("dou_name", "dou_sleep"), ("walnut_yesterday",), ()),
    ("compound", "用户喜欢喝什么，今天想吃什么", None, ("user_tea", "user_noodles"), ("walnut_food",), ()),
    ("compound", "核桃早上吃了什么，晚上会做什么", None, ("walnut_food", "walnut_night"), ("user_coffee", "user_noodles"), ()),
    ("compound", "用户上周去了哪里，在那里吃了什么", None, ("suzhou", "suzhou_food"), ("user_shanghai", "mom_fish"), ()),
    ("compound", "用户觉得恐怖片怎样，慢节奏剧情呢", None, ("user_horror", "slow_movie"), ("lin_comedy",), ()),
    ("compound", "今天下午核桃和豆豆各在干什么", None, ("walnut_window", "dou_ball"), ("user_clouds", "sister_cloud"), ()),
    ("compound", "妈妈住在哪，上周做了什么菜", None, ("user_mom_city", "mom_fish"), ("suzhou_food", "brother"), ()),
    ("compound", "用户今天早上喝了什么，下午在加班吗", None, ("user_coffee", "user_overtime"), ("walnut_food", "user_clouds"), ()),
    ("compound", "小满叫什么，昨天下午她在干什么", None, ("sister_name", "sister_cloud"), ("walnut_window", "user_clouds"), ()),
    ("compound", "用户最近睡眠怎样，通勤听什么", None, ("sleep_late", "user_music"), ("user_run",), ()),
    ("compound", "核桃下午在窗台做什么，绿萝浇水了吗", None, ("walnut_window", "plant_water"), ("user_clouds",), ()),
    ("compound", "林晓喜欢什么，上周约用户去干什么", None, ("lin_comedy", "lin_movie"), ("user_horror", "suzhou"), ()),
]

_SUBJECT: list[_Case] = [
    ("subject", "核桃下午在干什么", "walnut_window", ("walnut_window",), ("user_clouds", "dou_ball", "sister_cloud"), ()),
    ("subject", "用户今天下午在干什么", None, ("user_clouds", "user_overtime"), ("walnut_window", "dou_ball"), ()),
    ("subject", "豆豆下午在干什么", "dou_ball", ("dou_ball",), ("walnut_window", "user_clouds"), ()),
    ("subject", "小满昨天下午在看什么", "sister_cloud", ("sister_cloud",), ("walnut_window", "user_clouds"), ()),
    ("subject", "核桃昨天在干什么", "walnut_yesterday", ("walnut_yesterday",), ("dou_sleep", "meeting"), ()),
    ("subject", "豆豆昨天在干什么", "dou_sleep", ("dou_sleep",), ("walnut_yesterday", "meeting"), ()),
    ("subject", "林晓上周看了什么", "lin_movie", ("lin_movie",), ("user_horror", "slow_movie"), ()),
    ("subject", "妈妈做了什么菜", "mom_fish", ("mom_fish",), ("suzhou_food", "user_noodles"), ()),
    ("subject", "用户昨天做了什么菜", None, (), ("mom_fish", "suzhou_food"), ()),
    ("subject", "核桃早上吃了什么", "walnut_food", ("walnut_food",), ("user_coffee", "user_noodles"), ()),
    ("subject", "用户早上喝了什么", "user_coffee", ("user_coffee",), ("walnut_food", "user_tea"), ()),
    ("subject", "谁在准备考试", "sister_exam", ("sister_exam",), ("user_overtime", "user_book"), ()),
    ("subject", "谁住在成都", "user_mom_city", ("user_mom_city",), ("brother", "user_hangzhou"), ()),
    ("subject", "谁住在杭州", None, ("brother", "user_hangzhou"), ("user_mom_city", "user_shanghai"), ()),
    ("subject", "谁今天下午看了云", "user_clouds", ("user_clouds",), ("walnut_window", "sister_cloud"), ()),
]

_TIME: list[_Case] = [
    ("time", "昨天核桃在哪睡的", "walnut_yesterday", ("walnut_yesterday",), ("walnut_window", "dou_sleep"), ()),
    ("time", "今天下午下过雨吗", "rain", ("rain",), ("plant_water",), ()),
    ("time", "上周用户去了哪里", "suzhou", ("suzhou",), ("user_shanghai", "user_hangzhou"), ()),
    ("time", "用户最近睡得怎么样", "sleep_late", ("sleep_late",), ("walnut_yesterday",), ()),
    ("time", "昨天上午用户在干什么", "meeting", ("meeting",), ("user_overtime", "user_clouds"), ()),
    ("time", "今天早上用户喝了什么", "user_coffee", ("user_coffee",), ("user_tea", "walnut_food"), ()),
    ("time", "核桃晚上会做什么", "walnut_night", ("walnut_night",), ("walnut_yesterday", "walnut_food"), ()),
    ("time", "用户以前住在哪里", "user_hangzhou", ("user_hangzhou",), ("user_shanghai",), ()),
    ("time", "上个月用户读了什么", "user_book", ("user_book",), ("lin_movie", "slow_movie"), ()),
    ("time", "上周妈妈做了什么", "mom_fish", ("mom_fish",), ("suzhou_food",), ()),
]

_EVENT: list[_Case] = [
    ("event", "核桃今天下午是在睡觉吗", "walnut_window", ("walnut_window",), ("walnut_yesterday", "dou_sleep"), ()),
    ("event", "用户今天下午是在加班还是看云", None, ("user_overtime", "user_clouds"), ("walnut_window",), ()),
    ("event", "核桃有没有追球", None, (), ("dou_ball",), ()),
    ("event", "豆豆有没有看云", None, (), ("walnut_window", "user_clouds"), ()),
    ("event", "用户今天有没有去医院", None, (), ("meeting", "suzhou"), ()),
    ("event", "核桃吃的是鱼还是面条", "walnut_food", ("walnut_food",), ("user_noodles",), ()),
    ("event", "用户想吃的是面条还是鱼", "user_noodles", ("user_noodles",), ("walnut_food",), ()),
    ("event", "绿萝上周浇水了吗", "plant_water", ("plant_water",), ("walnut_window",), ()),
    ("event", "用户怕的是虫子还是恐怖片", "bugs", ("bugs",), (), ()),
    ("event", "用户觉得有意思的是恐怖片还是喜剧", "user_horror", ("user_horror",), (), ()),
]

_SIMILAR: list[_Case] = [
    ("similar", "谁趴在窗台上看云", "walnut_window", ("walnut_window",), ("sister_cloud", "user_clouds"), ()),
    ("similar", "谁在窗边看云", "sister_cloud", ("sister_cloud",), ("walnut_window", "user_clouds"), ()),
    ("similar", "下午看云的是用户本人吗", "user_clouds", ("user_clouds",), ("walnut_window",), ()),
    ("similar", "更黏人的是核桃还是豆豆", "walnut_clingy", ("walnut_clingy",), ("dou_ball", "dou_sleep"), ()),
    ("similar", "昨天下午睡了一下午的有谁", None, ("walnut_yesterday", "dou_sleep"), ("user_tired",), ()),
    ("similar", "追球的是哪只", "dou_ball", ("dou_ball",), ("walnut_window",), ()),
    ("similar", "看喜剧的是谁", "lin_comedy", ("lin_comedy",), ("user_horror",), ()),
    ("similar", "读推理小说的是谁", "user_book", ("user_book",), ("lin_movie",), ()),
    ("similar", "通勤听慢歌的是谁", "user_music", ("user_music",), ("slow_movie",), ()),
    ("similar", "在家躺了一天的是谁", "user_tired", ("user_tired",), ("walnut_yesterday", "dou_sleep"), ()),
]

_CROSS: list[_Case] = [
    ("cross", "还记得那只猫的名字吗", "walnut_name", ("walnut_name",), ("dou_name",), ()),
    ("cross", "它是不是比以前更黏人", "walnut_clingy", ("walnut_clingy",), ("dou_ball",), ("我们刚才在说核桃",)),
    ("cross", "我是不是说过最喜欢恐怖片", "user_horror", ("user_horror",), ("lin_comedy",), ()),
    ("cross", "我妈是不是住在成都", "user_mom_city", ("user_mom_city",), ("brother",), ()),
    ("cross", "我是不是从杭州搬到上海", None, ("user_hangzhou", "user_shanghai"), ("user_mom_city",), ()),
    ("cross", "上周那趟旅行去的是哪里", "suzhou", ("suzhou",), ("user_shanghai",), ()),
    ("cross", "妹妹是不是在准备考试", "sister_exam", ("sister_exam",), ("user_overtime",), ()),
    ("cross", "我是不是不吃香菜", "user_cilantro", ("user_cilantro",), ("user_noodles",), ()),
    ("cross", "邻居家的狗是不是叫豆豆", "dou_name", ("dou_name",), ("walnut_name",), ()),
    ("cross", "我是不是经常很晚才睡", "sleep_late", ("sleep_late",), ("walnut_night",), ()),
]

_REFERENCE: list[_Case] = [
    ("reference", "它下午在干什么", "walnut_window", ("walnut_window",), ("dou_ball", "user_clouds"), ("今天说到核桃",)),
    ("reference", "它昨天在干什么", "dou_sleep", ("dou_sleep",), ("walnut_yesterday",), ("邻居的豆豆",)),
    ("reference", "她在准备什么", "sister_exam", ("sister_exam",), ("user_overtime",), ("妹妹小满",)),
    ("reference", "它趴着看外面", "walnut_window", ("walnut_window",), ("dou_ball", "user_tired"), ()),
    ("reference", "它下午在干什么", None, (), ("user_clouds", "walnut_window", "dou_ball"), ("核桃和豆豆都出门了",)),
]

_NONE: list[_Case] = [
    ("none", "用户的车是什么颜色", None, (), ("walnut_name", "user_shanghai"), ()),
    ("none", "核桃会不会游泳", None, (), ("walnut_window", "walnut_yesterday"), ()),
    ("none", "豆豆的生日是哪天", None, (), ("dou_name", "dou_ball"), ()),
    ("none", "小满喜欢什么乐器", None, (), ("sister_exam", "user_music"), ()),
    ("none", "林晓住在哪个城市", None, (), ("lin_comedy", "user_shanghai"), ()),
    ("none", "用户的工号是多少", None, (), ("user_overtime", "meeting"), ()),
    ("none", "绿萝是谁送的", None, (), ("plant_water",), ()),
    ("none", "用户会不会说法语", None, (), ("user_book", "user_shanghai"), ()),
    ("none", "昨天晚上下雪了吗", None, (), ("rain", "walnut_yesterday"), ()),
    ("none", "核桃上过学吗", None, (), ("walnut_arrive", "sister_exam"), ()),
]

CASES: list[dict[str, object]] = []
for kind, query, top1, recall, forbid, context in (
    _SINGLE + _COMPOUND + _SUBJECT + _TIME + _EVENT + _SIMILAR + _CROSS + _REFERENCE + _NONE
):
    CASES.append({
        "kind": kind,
        "query": query,
        "top1": top1,
        "recall": recall,
        "forbid": forbid,
        "context": context,
    })
