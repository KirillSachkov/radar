"""One fixed public example. Only a disposable database may be initialized."""
import json

from .models import Models, Route


def fixture(route, body):
    system = body["messages"][0]["content"]
    if "# Tool planning" in system:
        data = {"tool_requests": []}
    elif "# Block contract" in system:
        content = {
            "summary": ("Релиз", "Вышел Atlas. Теперь редактор может искать повторы."),
            "background": ("Контекст", "Ранее доступен был только импорт ленты."),
            "task": ("Задача", "Найти повторы перед публикацией подборки."),
            "example": ("Пример", "Загрузить две одинаковые записи в Atlas и проверить метки."),
            "access": ("Доступ", "Вход по приглашению."),
            "limitations": ("Ограничения", "Поиск работает только в одной ленте."),
            "reader": ("Задача читателя", "Не пропустить новую деталь в похожих новостях."),
            "angle": ("Ракурс", "Показать, как отличить повтор от дополнения к заметке."),
        }
        blocks = [dict(id=k, title=t, content=c) for k, (t, c) in content.items()
                  if f"- `{k}` required" in system]
        data = dict(title="Atlas ищет повторы", blocks=blocks)
    else:
        data = dict(score=8, reason="Можно проверить на одной ленте",
                    summary="Вышел Atlas с поиском повторов", tags=["редактура"])
    return dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(data)))],
                usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7))


def prepare(archive, project, at):
    if archive.db.execute("SELECT 1 FROM grants WHERE source!='demo:video' OR project!=?", (project,)).fetchone():
        raise ValueError("Для демонстрации нужна отдельная база")
    source = "demo:video"
    archive.grant(project, source)
    item = dict(external_id="demo", source_url="https://video.example.org/1",
                text="Вышел Atlas с поиском повторов в одной ленте. Ранее был только импорт. Вход по приглашению.",
                primary=True, published_at=at, links=["https://example.org/atlas"])
    if not archive.observations(project, source=source):
        archive.ingest(dict(schema=1, mode="live", source=source, run="example", adapter_revision="demo:1",
                            observed_at=at, items=[item]))
    route = Route("https://demo.invalid/v1", "fixture", "fixture", 1, 1)
    models = Models(archive, text=[route], transport=fixture)
    models.allow(project, source, providers=[route.url])
    models.budgets(200000, {project: 200000})
    return models
