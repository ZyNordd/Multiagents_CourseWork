"""Автор, проверяющий и память одного сеанса. Пользовательский код не исполняется."""
import ast
import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parent
SAMPLE = (ROOT / "examples" / "find_setting.py").read_text(encoding="utf-8").strip()
CONTRACT = "settings - словарь со строковыми ключами. name - строка."
PROMPT = (ROOT / "author_prompt.txt").read_text(encoding="utf-8").strip()
DASHES = re.compile(r"[\u2010-\u2015\u2212]")


class InputError(ValueError):
    pass


class ProviderError(RuntimeError):
    pass


def function_node(source):
    try:
        tree = ast.parse(source, type_comments=True)
        compile(tree, "<function>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise InputError("Не удалось разобрать Python-код. Проверьте синтаксис и отступы.") from exc
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise InputError("Вставьте одну обычную функцию def без внешних импортов и других объявлений.")
    return tree.body[0]


def parameters(fn):
    args = fn.args
    return [p for p in [*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg] if p]


def normalized(fn):
    fn = copy.deepcopy(fn)
    if ast.get_docstring(fn, clean=False) is not None:
        fn.body.pop(0)
    for param in parameters(fn):
        param.annotation = None
    fn.returns = None
    return ast.dump(fn, include_attributes=False)


def inspect_code(original, candidate):
    """Сравнить сигнатуру и тело без внешних аннотаций и начального docstring."""
    before = function_node(original)
    try:
        after = function_node(candidate)
    except InputError as exc:
        return {"синтаксис и структура": False}, [str(exc)]
    args = parameters(after)
    doc = ast.get_docstring(after) or ""
    section_names = set(re.findall(r"^\s*(Args|Returns|Yields):\s*$", doc, re.M))
    checks = {
        "одна функция": True,
        "аннотации параметров и результата": all(p.annotation is not None for p in args) and after.returns is not None,
        "docstring с разделами": bool(doc) and (not args or "Args" in section_names)
                                 and bool(section_names & {"Returns", "Yields"}),
        "в документации используются только обычные дефисы": not DASHES.search(doc),
        "сохранены тело и сигнатура без аннотаций": normalized(before) == normalized(after),
    }
    problems = [f"Не пройдена проверка «{name}»." for name, ok in checks.items() if not ok]
    return checks, problems


@dataclass
class Session:
    source: str
    context: str
    mode: str
    model: str
    state: str = "new"
    question: str = ""
    result: str = ""
    answers: list = field(default_factory=list)
    events: list = field(default_factory=list)

    def log(self, sender, recipient, message, **data):
        self.events.append(dict(sender=sender, recipient=recipient, message=message, **data))


def demo_author(session, feedback):
    if session.source.strip() != SAMPLE or session.context.strip() != CONTRACT:
        raise InputError("Для своих исходных данных выберите OpenRouter. В примере используется find_setting.")
    choices = {"str": ("str", "Строки"), "строки": ("str", "Строки"),
               "int": ("int", "Целые числа"), "целые числа": ("int", "Целые числа"),
               "bool": ("bool", "Логические значения"), "логические значения": ("bool", "Логические значения")}
    answer = session.answers[-1]["answer"].casefold().strip(" .!") if session.answers else ""
    if answer not in choices:
        question = "Какого типа значения хранятся в settings?"
        if session.answers:
            question += " В примере доступны строки, целые числа и логические значения."
        return {"action": "ask", "question": question}, "Демонстрационные правила"
    typ, description = choices[answer]
    code = f'''def find_setting(settings: dict[str, {typ}], name: str) -> {typ} | None:
    """Возвращает настройку по имени.

    Args:
        settings: Словарь настроек со строковыми ключами. {description} хранятся как значения.
        name: Имя настройки.

    Returns:
        Значение настройки или None, если ключ отсутствует.
    """
    return settings.get(name)'''
    return {"action": "draft", "code": code}, "Демонстрационные правила"


def router_author(session, feedback, key):
    if not key:
        raise InputError("Введите API-ключ в настройках OpenRouter.")
    payload = {"source": session.source, "context": session.context, "clarifications": session.answers,
               "review": feedback}
    body = {"model": session.model, "temperature": 0.1, "messages": [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]}
    req = request.Request("https://openrouter.ai/api/v1/chat/completions",
                          data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", f"Bearer {key}")
    try:
        with request.urlopen(req, timeout=55) as resp:
            response = json.load(resp)
    except error.HTTPError as exc:
        detail = {401: "Проверьте API-ключ.", 402: "Проверьте баланс или выберите бесплатную модель.",
                  429: "Лимит запросов исчерпан. Повторите позже."}.get(exc.code, "Проверьте имя модели и повторите запрос.")
        raise ProviderError(f"OpenRouter вернул HTTP {exc.code}. {detail}") from exc
    except (OSError, ValueError) as exc:
        raise ProviderError("Не удалось получить ответ OpenRouter. Проверьте подключение и повторите запрос.") from exc
    try:
        content = response["choices"][0]["message"]["content"].strip()
        fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S)
        decision = json.loads(fenced[1] if fenced else content)
        actual_model = response.get("model") or session.model
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ProviderError("Модель вернула ответ вне ожидаемого формата JSON. Повторите запрос или выберите другую модель.") from exc
    return decision, actual_model


def advance(session, author, reply=None):
    if reply is not None:
        if session.state != "waiting":
            raise InputError("Этот сеанс уже завершён.")
        session.answers.append({"question": session.question, "answer": reply})
        session.log("Пользователь", "Автор", reply)
    else:
        session.log("Пользователь", "Автор", "Передал функцию и исходные сведения.",
                    source=session.source, context=session.context)
    feedback = None
    for attempt in range(2):
        decision, model = author(session, feedback)
        if not isinstance(decision, dict):
            raise ProviderError("Формат решения автора не распознан.")
        action = decision.get("action")
        if action not in ("ask", "draft"):
            raise ProviderError("Действие автора не распознано.")
        value = decision.get("question" if action == "ask" else "code")
        if not isinstance(value, str) or not value.strip() or len(value) > 40000:
            raise ProviderError("Ответ автора не содержит вопроса или допустимого черновика.")
        if action == "ask":
            session.question = DASHES.sub("-", value.strip())
            session.state = "waiting"
            session.log("Автор", "Пользователь", session.question, model=model)
            return
        draft = value.strip()
        session.log("Автор", "Проверяющий", "Передаю типизированную функцию на проверку.", model=model, code=draft)
        checks, issues = inspect_code(session.source, draft)
        session.log("Проверяющий", "inspect_code", "Сравниваю исходник с черновиком.", checks=checks)
        if not issues:
            session.state, session.result, session.question = "done", draft, ""
            session.log("Проверяющий", "Пользователь", "Проверки пройдены. Возвращаю функцию.")
            return
        feedback = {"draft": draft, "issues": issues}
        if attempt == 0:
            session.log("Проверяющий", "Автор", " ".join(issues) + " Исправьте черновик.")
        else:
            session.state, session.question = "rejected", ""
            session.log("Проверяющий", "Пользователь", "Повторный черновик отклонён. " + " ".join(issues))
