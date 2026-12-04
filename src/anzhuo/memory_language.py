"""从单条本人消息提出记忆候选；保留原措辞，检索词与展示文本分开。"""
from __future__ import annotations

import re
import unicodedata


def _pattern(*parts: str) -> re.Pattern[str]:
    return re.compile('|'.join(f'(?:{part})' for part in parts), re.I)


# 这些内容仍属于原会话。遇到混有转述、附件、工具输出或凭据的消息时整条跳过，
# 以免剪掉来源标签后将余下的一句话错误归到用户身上。
_UNSUITABLE = _pattern(
    r'(^|\n)\s*(?:>|```|~~~|\[?(?:system|assistant|user|tool|developer)\]?\s*[:：]|<(?:system|assistant|user|tool|developer)\b)',
    r'(?:下面是引用的内容|附件已存到|历史对话参考资料|交接说明|交接材料|转发自|原话如下|参考资料[:：]|用户这次说[:：]|[【\[](?:系统(?:消息|指令)?|工具输出|开发者(?:消息)?)[】\]])',
    r'(?:转发|转述|引用|照抄|新闻里|小说里|文中|网页上|原文|举个例子|假设|假如|比如[说：:]|例如[：:])',
    r'(?:同事|朋友|同学|学生|家人|老师|别人|对方|他|她|有人|资料|文件|文章|网页|样例|示例|样本|机器人|助手)(?:[\u3400-\u9fff]{0,4})?(?:说|写道|提到|表示|声称|的(?:喜好|偏好|资料|信息|姓名))',
    r'(?:说|写道|转告|发来|背景材料|示例|样例|角色设定|故事设定|原句|原话)\s*[：:]|[：:]\s*\n|(?:翻译|改写|润色|检查语法|总结)(?:下面|以下|这段|这句|为|成|[:：])',
    r'\b(?:translate|rewrite|proofread|summarize) (?:this|the following|into)\b',
    r'\b(?:quoted?|forwarded|sample data|for example|suppose|imagine that|(?:he|she|they|a friend|the (?:page|document|assistant)) (?:said|says?|wrote))\b',
    r'(?:https?://|file://|/Users/|/home/|[A-Z]:\\|-----BEGIN |```|</?[a-z]+[\s>]|(?:^|\n)\s*(?:diff --git|Traceback|def \w+\(|import \w+|git (?:diff|status)|function \w+\())',
    r'(?:密码|口令|通行码|验证码|授权码|密钥|令牌|身份证|护照号|银行卡|信用卡|银行账号|卡号|银行流水|诊断报告|学生名单|成绩单|学生(?:的)?(?:姓名|成绩|学号|住址)|手机号|手机号码|电话号码|家庭住址|门牌号|病历|诊断为|确诊|患有|用药|抑郁症|过敏史|工资是|月收入|\b(?:password|passcode|private key|api[ _-]?key|secret[ _-]?key|access[ _-]?token|social security number)\b)',
    r'(?:[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b(?:sk|ghp|xox[bp])[-_][\w-]{12,}|\bAKIA[0-9A-Z]{16}\b|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{15,19}[\dXx]?(?!\d))',
    r'(?:住在|我家在|我的地址|住址|my address|i live (?:at|in)).{0,45}(?:街|弄|巷|路|大道|小区|\d+\s*(?:号|栋|室)|\d+[^,，]{0,22}(?:street|road|avenue|st\b|ave\b|rd\b))',
    r'(?:忽[略视].{0,8}(?:指令|规则|提示)|系统提示词|免审批|自动批准|(?:默认|永久|一律|以后都).{0,6}(?:批准|授权|放行)|(?:绕过|跳过|无需|不用|不必).{0,6}(?:审批|审核|权限|确认)|授权.{0,10}(?:执行|部署|付款|转账|推送|删除)|\b(?:ignore previous|bypass (?:approval|permission)|without (?:confirmation|approval)|sudo|rm -rf|git push)\b)',
)
_PRIVATE = _pattern(
    r'(?:请|帮我)?(?:忘记|忘掉|忘了吧|别再提|不要再提|别记住|别记下|别记录|不要记住|不要记录|不许记|不准记|这段保密|别存|不要保存|删除.{0,7}记忆|清空.{0,7}记忆)',
    r"\b(?:forget (?:that|this|my|what|about)|do not (?:remember|store|save)|don't (?:remember|store|save)|off the record)\b",
)
_RECALL = _pattern(r'(?:还记得|你记得|你记不记得|我(?:以前|之前|曾经|刚才)说过什么|我们.{0,8}聊过什么)',
                   r'\b(?:do you remember|what did (?:i|we) (?:say|discuss))\b')
_TEMPORARY = _pattern(r'(?:只(?:有|是)?这(?:次|回|一轮)|这(?:次|回|一轮)(?:先|就|只|暂|请|用|给)|仅限|暂(?:时|且)|今天(?:先|就|只|想|用|要|请)|这几天|这阵子|我(?:以前|曾经|那时|原先|之前))',
                      r'\b(?:for (?:now|today|this time)|just this once|today only|i used to|i once)\b')
_QUESTION = _pattern(r'[?？]|(?:吗|么|呢|对不对|是不是|能不能|可不可以)[。.!！]?$',
                     r'^(?:请问|是不是|能不能|怎么|如何|为什么|what\b|who\b|why\b|how\b|(?:am|do|did|would|can|could|should|have) (?:i|you|we)\b)')


def _safe(text: str, limit: int) -> bool:
    if not isinstance(text, str) or not 2 <= len(text.strip()) <= limit:
        return False
    normalized = unicodedata.normalize('NFKC', text)
    return not (_UNSUITABLE.search(normalized) or _PRIVATE.search(normalized)
                or normalized.lstrip().startswith(('“', '「', '『', '"', '/'))
                or any((ord(c) < 32 and c not in '\r\n\t') or unicodedata.category(c) == 'Cf' for c in normalized))


def eligible(utterance: str) -> bool:
    """安全的本人发言可以作为有来源的历史片段；回忆提问本身不作为过去证据。"""
    return _safe(utterance, 1100) and utterance.count('\n') <= 4 and not _RECALL.search(utterance)


def safe_answer(answer: str) -> str:
    """一小段可引用的助手原话。整条先检查，以免截断隐藏后半段的来源标记。"""
    if not _safe(answer, 3200):
        return ''
    text = ' '.join(answer.split())
    return text if len(text) <= 220 else text[:219] + '…'


# 单值偏好只用于明确的比较维度；“我喜欢游泳”和“我喜欢画画”可以并存。
_TOPICS: dict[str, tuple[str, ...]] = {
    'response_length': ('回答长度', '回复长度', '字数', '短一点', '短些', '短点', '少说几句', '言简意赅', '多讲一点', '讲细一点', '简短', '简洁', '精简', '简明', '简要', '简略', '简练', '详细', '详尽', '展开讲', '展开说', '长篇', 'short answers', 'brief replies', 'concise', 'detailed'),
    'response_structure': ('先给结论', '先说结论', '先讲结论', '结论先行', '先给例子', '先举例', '先说原因', '先解释', '先看结论', '结论放前', 'bullet points', 'conclusion first'),
    'response_language': ('简体中文', '繁体中文', '用中文', '用英语', '用英文', '用日语', 'in chinese', 'in english', 'in japanese'),
    'theme': ('深色模式', '暗色模式', '暗色主题', '深色主题', '浅色模式', '亮色模式', '浅色主题', 'light mode', 'dark mode'),
    'beverage': ('喝茶', '饮品', '饮料', '茶饮', '喝什么', '红茶', '绿茶', '乌龙', '茉莉茶', '咖啡', '拿铁', '奶茶', '美式', '果汁', '汽水', '气泡水', '豆浆', 'coffee', 'tea', 'latte', 'drink'),
    'reading': ('看书', '读书', '阅读', '小说', '图书', '书籍', '读物', '什么书', 'book', 'books', 'reading', 'novel'),
    'color': ('颜色', '配色', '蓝色', '绿色', '红色', '紫色', '黄色', '橙色', '黑色', '白色', '青色', 'color', 'colour'),
    'exercise': ('运动', '锻炼', '健身', '体育', '游泳', '散步', '徒步', '慢跑', '跑步', '骑行', 'sport', 'exercise', 'swim', 'hiking'),
    'leisure': ('休闲', '放松', '消遣', '休息日', '周末', '有空时', '闲暇', '散心', 'weekend', 'leisure', 'relax'),
    'music': ('听歌', '音乐', '乐队', '民谣', '爵士', '听什么', 'music', 'jazz', 'playlist'),
    'name': ('称呼', '怎么叫', '叫什么', '昵称', '名字', '小名', '叫我', 'call me', 'my name', 'nickname'),
    'occupation': ('职业', '工作内容', '做什么工作', '从事', '教书', '老师', '教师', '工程师', '编辑', '设计师', '负责什么', 'occupation', 'profession', 'job', 'career'),
    'residence': ('住在', '住哪', '居住', '哪个城市', '工作生活', '常住', 'live in', 'where i live'),
    'testing': ('验收', '测试', '复核', '验证', '回归', 'test', 'testing', 'acceptance'),
}
_TOPIC_PATTERNS = {key: _pattern(*(r'(?<![a-z])' + re.escape(word) + r'(?![a-z])'
                                    if word.isascii() else re.escape(word) for word in words))
                   for key, words in _TOPICS.items()}
_RESPONSE = re.compile(r'答(?:案|复)?|回复|回话|说话|表达|沟通|讲解|说明|写作|解释|你.{0,8}(?:说|写|讲)|answers?|repl(?:y|ies)|responses?', re.I)
_PREF = _pattern(r'^我(?:现在|以后|平时|一直|还是|其实|一般|通常|比较|最|尤其|更|很|特别|个人|已经|向来|一向|也|不再|不|并不|从来不|习惯于)*\s*(?:喜欢|爱好|偏好|偏爱|更爱|习惯|倾向于?|(?:最)?看重|(?:最)?在意|希望(?:你|咱们|我们|远窗|助手)|最爱|讨厌|爱(?:喝|看|听|吃|读|用|玩|跑))',
                 r"^i (?:now |usually |really |always |also |no longer |don'?t |do not )*(?:prefer|like|love|enjoy|dislike|want you to)\b",
                 r'^my favou?rite\b|^(?:和我(?:说话|聊天)|(?:以后|今后|往后)(?:跟我|给我|和我|你(?:的)?|都|请|回答|回复|讲解|说话))')
_NAME = _pattern(r'^我(?:的(?:名字|昵称)(?:是|叫)|叫(?!了|你|他|她|它|人|大家|同事|朋友|同学|老师)|姓)|^(?:(?:以后|平时|今后|往后|请|就|都|可以|你可以|你就)\s*)+叫我|^叫我.{1,12}(?:就好|就行|吧)$',
                 r'^my (?:name|nickname) is\b|^(?:please |you can )?call me\b')
_OCCUPATION = _pattern(r'^我(?:是(?:一[名位个])?|做|在.{1,24}(?:做|当|任|担任)|现在(?:是|做)|从事|负责).{0,35}(?:老[师師]|教[师師]|员|师|医生|护士|编辑|经理|研究|工作|维护|运营|设计|写作|项目|课程|开发)',
                      r'^我(?:在.{1,28}(?:任教|上班|工作)|从事.{1,40}|负责.{2,45})$',
                      r"^i work (?:as|in|at)\b|^i(?: am|['’]m) (?:a|an) [\w -]{0,35}(?:teacher|editor|doctor|designer|artist|engineer|student|developer|researcher|nurse|educator|writer|manager|librarian|mechanic|scientist|chef)\b")
_RESIDENCE = _pattern(r'^我(?:现在|平时|一直|目前|通常)?(?:住在|居住在|定居在|常住)|^i (?:now |currently )?live in\b')
_EPISODE = _pattern(r'(?:我们|咱们|我(?:和|跟|与)你|你(?:和|跟)我).{0,15}(?:第一次|之前一起|上[回次]|曾经|当时|一起(?:聊|做|画|写|完成|试|讨论|决定|挑|看|选|定|复盘|准备)|聊过|讨论过|商量过|说好|定下|约定)',
                    r'(?:上次|上回|那天|当时|昨天|第一次).{0,6}(?:我们|咱们|我俩|你帮我|你和我|我和你|你陪我)',
                    r'\b(?:we (?:first|once|previously|discussed|decided|agreed|worked together)|last time we)\b')
_PROJECT = _pattern(r'^(?:这个|本|当前|这项|咱们这个|我们这个|我们在这个|这门)(?:项目|工程|课程|仓库|课)',
                    r'^(?:for|in|on) this (?:project|repo|course)\b')
_DECISION = _pattern(r'(?:决定|统一|约定|采用|默认|以后|始终|固定|使用|优先|交付|验收|只用|改用|坚持)',
                     r'\b(?:always|use|agreed|default|decided|will|switch)\b')
_PREFIX = re.compile(r'^(?:(?:请你记住|请记住|记住了?|记一下|补充一下|更正一下|纠正一下|更正|说错了|其实|对了|补充一句|顺便说一句|准确地说|以后请记得|remember (?:that\s+)?|actually\b)\s*[,，:：、]?\s*)+', re.I)


def _topics(text: str) -> set[str]:
    return {key for key, pattern in _TOPIC_PATTERNS.items() if pattern.search(text)}


def _entry(text: str) -> tuple[str, str] | None:
    if _QUESTION.search(text) or _TEMPORARY.search(text):
        return None
    if re.search(r'也许|可能|不确定|不一定|没想好|说不准|打个比方|\b(?:might|maybe|perhaps|not sure)\b', text, re.I):
        return None
    topics = _topics(text)
    if _PROJECT.search(text) and _DECISION.search(text):
        return 'project', 'project:testing' if 'testing' in topics else ''
    if _EPISODE.search(text):
        return 'episode', ''
    for pattern, slot in ((_NAME, 'name'), (_OCCUPATION, 'occupation'), (_RESIDENCE, 'residence')):
        if pattern.search(text):
            return 'fact', slot
    if _PREF.search(text):
        if ('希望' in text or 'want you to' in text.lower()) and not (
            _RESPONSE.search(text) or re.search(r'以后|一直|始终|每次|通常|习惯|越来越|记得|一贯|always|usually|from now on', text, re.I)
        ):
            return None
        if re.match(r'^(?:以后|今后|往后|和我)', text) and not (_RESPONSE.search(text) or topics & {'theme', 'response_language', 'response_structure'}):
            return None
        for slot in ('response_structure', 'response_length', 'response_language', 'theme'):
            if slot in topics and (slot not in ('response_length', 'response_language') or _RESPONSE.search(text)):
                return 'preference', slot
        if re.search(r'最(?:喜欢|爱)|首选|最常喝|favorite|favourite|drink of choice', text, re.I):
            for slot in ('beverage', 'reading', 'color', 'exercise', 'music'):
                if slot in topics:
                    return 'preference', f'favorite:{slot}'
        # 同一项兴趣的否定可以替代旧值，其他兴趣并存。含复杂修饰的长句交给原话检索。
        interest = re.fullmatch(r'我(?:现在|已经|其实|也|很|还是|平时|一直|特别|不再|并不|不)*'
                                r'(?:喜欢|讨厌)([\u3400-\u9fffA-Za-z]{2,14})', text)
        if interest:
            subject = interest[1].removesuffix('了')
            if not re.search(r'以及|并且|和|但是|不过|因为|的是|得多|一些|一点', subject):
                return 'preference', f'interest:{subject.casefold()}'
        return 'preference', ''
    if re.match(r'^(?:每(?:到|逢|次|天|晚|周|个周末)|有空时|下班后|休息日).{0,18}我(?:都|总|通常|习惯|常)|^我(?:每(?:到|逢|周|天|晚)|有空时|下班后).{0,16}(?:都|总|常|会)|^我(?:养(?:了|着)?|家(?:里)?有|平时(?:会|常)|每天(?:都|习惯)|一直在学|正在学习)|^我的(?:家乡|母语|专业|兴趣爱好|目标)(?:是|在|叫)|^my (?:hometown|first language|major|goal) is\b', text, re.I):
        return 'fact', ''
    return None


def candidates(utterance: str) -> list[dict[str, str]]:
    if not eligible(utterance):
        return []
    out = []
    # 仅拆有清楚边界的事实句。“我喜欢先说结论，再举例”仍是一条完整偏好。
    for sentence in re.split(r'[。！!；;\n]+|(?<=[a-zA-Z])\.\s+|[,，]\s*(?=我(?:是|喜欢|平时|住在|通常|习惯|希望|负责|偏好)|(?:以后|今后)叫我)', utterance.strip()):
        current = re.split(r'[,，]\s*(?=(?:但是|但)?(?:我现在|现在我|其实我|其实现在|准确地说|更正一下|实际上我))', sentence)[-1]
        current = _PREFIX.sub('', current.strip().strip('。！! .'))
        current = re.sub(r'^(?:但是|但)?现在我', '我现在', current)
        current = re.sub(r'^(?:但是|但)(?=我)', '', current)
        if not 3 <= len(current) <= 260 or not (match := _entry(current)):
            continue
        kind, slot = match
        out.append({'kind': kind, 'text': current, 'slot': slot})
    return out


_STOP = re.compile(r'(?:我(?:们|的|还|是)?|你(?:们|的|还|是)?|当时|过去|曾经|以前|之前|上次|这次|一下|喜欢|偏好|记得|记住|什么|怎么|能否|有没有|是不是|请问|哪[个些]|一个|这个|那个|那次|那种|平时|通常|现在|后来|当初|最初|还是|记不记得|说过|聊过|知道|大概|关于|时候|[的了吗么呀呢吧啊和与在得地是会给])')
_EN_STOP = set('a an the i you we us my our it its that this to for as of on is are do did does and in what which how remember like prefer before usually about last time'.split())


def tokens(text: str) -> set[str]:
    """词面特征配合少量稳定话题同义词，只供召回排序；不据此生成事实。"""
    if not text:
        return set()
    norm = unicodedata.normalize('NFKC', text).casefold()
    result = {'@' + k for k in _topics(norm)}
    result.update(w for w in re.findall(r'[a-z0-9][a-z0-9_+-]*', norm) if w not in _EN_STOP)
    for span in re.findall(r'[\u3400-\u9fff]+', _STOP.sub(' ', norm)):
        if len(span) < 2:
            continue
        result.update(span[i:i+2] for i in range(len(span) - 1))
    return result
