"""Первоначальное наполнение базы.

Порядок (первый старт с пустой БД):
  1. справочники: единицы, виды работ, типы техники;
  2. объект, секции/подобъекты, дерево зон, проекты, договоры;
  3. техника (12 единиц);
  4. штатная база персонала из imports/staff_workers.xlsx (652 сотрудника);
  5. учётные записи (пароль у всех демо-пользователей: `demo123`);
  6. свод по бетону и свод армирования + журнал цеха;
  7. операционные демо-данные (факты за неделю, отправленные отчёты,
     уведомления) — ТОЛЬКО при DEMO_DATA=1.

`python -m app.seed` — повторный запуск идемпотентен.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .database import SessionLocal, init_db
from .load_concrete import load_concrete
from .load_rebar import load_rebar, load_shop
from .load_staff import load_staff
from .models import (
    AlbumWorkItem,
    AuditLog,
    Contract,
    DrawingAlbum,
    FactMachinery,
    FactRebarItem,
    FactWorker,
    Machinery,
    MachineryType,
    Notification,
    Organization,
    Position,
    Project,
    RebarPosition,
    Section,
    ShiftMachineryItem,
    ShiftReport,
    ShiftRollcall,
    ShiftWorkItem,
    ShiftWorkRebarItem,
    ShiftWorkWorker,
    ShopRecord,
    Site,
    Speciality,
    Unit,
    User,
    Worker,
    WorkFact,
    WorkType,
    Zone,
    utcnow,
)
from .security import hash_password

SITE_NAME = "Аэровокзальный комплекс «Аэропорт Горно-Алтайск»"
DEMO_PASSWORD = "demo123"
RND = random.Random(4242)

UNITS = ["м3", "м2", "м.п.", "т", "кг", "шт", "компл.", "усл.ед.", "м"]

# 20 видов работ (этап 1)
WORK_TYPES: list[tuple[str, str, str, dict]] = [
    ("Разработка грунта экскаватором", "WT-01", "м3", {"category": "Земляные работы"}),
    ("Устройство песчаной подготовки", "WT-02", "м3", {"category": "Земляные работы"}),
    ("Устройство щебёночной подготовки", "WT-03", "м3", {"category": "Земляные работы"}),
    ("Устройство бетонной подготовки В15", "WT-04", "м3", {"category": "Бетонные работы",
                                                          "is_concrete": True}),
    ("Монтаж опалубки", "WT-05", "м2", {"category": "Бетонные работы"}),
    ("Устройство арматурного каркаса", "WT-06", "т", {"category": "Армирование",
                                                      "is_rebar": True, "is_hidden": True}),
    ("Бетонирование конструкций В25", "WT-07", "м3", {"category": "Бетонные работы",
                                                      "is_concrete": True, "is_hidden": True}),
    ("Бетонирование конструкций В30", "WT-08", "м3", {"category": "Бетонные работы",
                                                      "is_concrete": True, "is_hidden": True}),
    ("Уход за бетоном (укрытие, прогрев)", "WT-09", "м3", {"category": "Бетонные работы"}),
    ("Распалубка конструкций", "WT-10", "м2", {"category": "Бетонные работы"}),
    ("Гидроизоляция обмазочная", "WT-11", "м2", {"category": "Изоляционные работы",
                                                 "is_hidden": True}),
    ("Утепление плитное", "WT-12", "м3", {"category": "Изоляционные работы", "is_hidden": True}),
    ("Кладка стен из блоков", "WT-13", "м3", {"category": "Каменные работы"}),
    ("Монтаж металлоконструкций", "WT-14", "т", {"category": "Монтажные работы"}),
    ("Сварка монтажных стыков", "WT-15", "м.п.", {"category": "Монтажные работы",
                                                  "is_hidden": True}),
    ("Устройство кровли", "WT-16", "м2", {"category": "Кровельные работы"}),
    ("Заполнение оконных проёмов", "WT-17", "м2", {"category": "Отделочные работы"}),
    ("Штукатурка стен", "WT-18", "м2", {"category": "Отделочные работы"}),
    ("Устройство стяжки пола", "WT-19", "м2", {"category": "Отделочные работы"}),
    ("Устройство асфальтобетонного покрытия", "WT-20", "м2", {"category": "Благоустройство"}),
]

MACHINERY_TYPES = ["Автокран", "Экскаватор", "Автосамосвал", "Бетононасос", "Автобетоносмеситель",
                   "Погрузчик", "Бульдозер", "Компрессор", "Виброкаток", "Телескопический погрузчик"]
PLATES = ["М 412 КХ 04", "В 730 ОР 22", "Т 155 ЕС 04", "Н 903 ТТ 22", "А 220 МК 04",
          "Е 517 РС 22", "О 640 УВ 04", "С 812 АА 22", "К 305 НН 04", "Р 744 ЕМ 22",
          "У 128 СТ 04", "Х 961 ВО 22"]
MODELS = ["Ивановец 25 т", "Komatsu PC220", "КАМАЗ 65115", "Putzmeister BSF 36",
          "АБС 58146Z", "Амкодор 342В", "Четра Т-11", "ЗИФ ПВ-6/7", "DuoTandem",
          "Manitou MT 1440", "JCB 3CX", "Тонар 97400"]

SECTIONS = [("Секция 1", "1", False, 1), ("Секция 2", "2", False, 2),
            ("Секция 3", "3", False, 3), ("Секция 4", "4", False, 4),
            ("Подобъект: трибуны", "ТР", True, 5), ("Подобъект: перрон", "ПР", True, 6),
            ("Подобъект: тепловой пункт", "ТП", True, 7)]

PROJECTS = [
    ("Аэровокзальный комплекс — основное здание (секции 1–2)", "АВК-01"),
    ("Аэровокзальный комплекс — секции 3–4 и покрытие", "АВК-02"),
    ("Инженерные сети и тепловой пункт", "ИС-03"),
    ("Перрон, трибуны и благоустройство территории", "БЛ-04"),
]

USERS = [
    ("prorab", "Прораб участка №1", "foreman", "Прораб", "ПС-01", "Секция 1"),
    ("prorab2", "Прораб участка №2", "foreman", "Прораб", "ПС-02", "Секция 2"),
    ("shop_foreman", "Мастер арматурного цеха", "foreman", "Мастер цеха", "ЦЕХ-01", None),
    ("engineer", "Инженер ПТО", "engineer", "Инженер ПТО", None, None),
    ("manager", "Руководитель проекта", "manager", "Руководитель проекта", None, None),
    ("admin", "Администратор системы", "admin", "Администратор", None, None),
]


# --------------------------------------------------------------------------- #
def _unit(db: Session, name: str) -> Unit:
    u = db.scalar(select(Unit).where(Unit.name == name))
    if not u:
        u = Unit(name=name, code=name)
        db.add(u)
        db.flush()
    return u


def seed_refs(db: Session) -> dict:
    from .services.work_categories import ensure_work_type_category

    stats = {}
    for n in UNITS:
        _unit(db, n)
    stats["units"] = db.scalar(select(func.count(Unit.id)))

    for name, code, unit, extra in WORK_TYPES:
        wt = db.scalar(select(WorkType).where(WorkType.name == name))
        if not wt:
            fields = {**extra}
            category = fields.pop("category", None)
            wt = WorkType(name=name, code=code, unit_id=_unit(db, unit).id,
                          category_ref=ensure_work_type_category(db, category) if category else None,
                          **fields)
            db.add(wt)
    # цеховой вид работы «Изготовление арматурных деталей» создаётся загрузчиком журнала (is_shop)
    # 15 рабочих специальностей — полный набор справочника (не только встреченные в файле)
    from .load_staff import POSITION_SPECIALITY

    for spec in sorted(set(POSITION_SPECIALITY.values())):
        if not db.scalar(select(Speciality).where(Speciality.name == spec)):
            db.add(Speciality(name=spec))
    db.flush()

    for mt in MACHINERY_TYPES:
        if not db.scalar(select(MachineryType).where(MachineryType.name == mt)):
            db.add(MachineryType(name=mt))
    db.flush()
    db.commit()
    stats["work_types"] = db.scalar(select(func.count(WorkType.id)))
    stats["machinery_types"] = db.scalar(select(func.count(MachineryType.id)))
    stats["specialities"] = db.scalar(select(func.count(Speciality.id)))
    return stats


def seed_structure(db: Session) -> dict:
    site = db.scalar(select(Site).where(Site.name == SITE_NAME))
    if not site:
        site = Site(
            name=SITE_NAME, code="ГОР-АВК",
            address="Республика Алтай, Майминский район, с. Майма, ул. Аэропортовая, 1",
            customer="ФГУП «Администрация гражданских аэропортов (аэродромов)»",
            general_contractor="ООО «ВелесстройМонтаж»",
            start_date=date(2026, 3, 1), end_date=date(2027, 12, 30),
            description="Строительство аэровокзального комплекса: 4 секции основного здания, "
                        "подобъекты (трибуны, перрон, тепловой пункт), инженерные сети и "
                        "благоустройство. Этап 1 — ежедневный отчёт прораба.",
        )
        db.add(site)
        db.flush()

    sec_by_name: dict[str, Section] = {}
    for name, code, is_sub, order in SECTIONS:
        sec = db.scalar(select(Section).where(Section.site_id == site.id, Section.name == name))
        if not sec:
            sec = Section(site_id=site.id, name=name, code=code, is_subobject=is_sub, sort_order=order)
            db.add(sec)
            db.flush()
        sec_by_name[name] = sec

    # дерево зон
    root = db.scalar(select(Zone).where(Zone.site_id == site.id, Zone.parent_id.is_(None),
                                    Zone.name == "Аэровокзальный комплекс"))
    if not root:
        root = Zone(site_id=site.id, name="Аэровокзальный комплекс", code="АВК", kind="объект")
        db.add(root)
        db.flush()
        tree = {
            "Основное здание": [],
            "Подобъекты": [],
            "Наружные сети и благоустройство": ["Инженерные сети", "Перрон и проезды", "Озеленение"],
        }
        for parent_name, children in tree.items():
            p = Zone(site_id=site.id, parent_id=root.id, name=parent_name, kind="блок")
            db.add(p)
            db.flush()
            for i, ch in enumerate(children):
                db.add(Zone(site_id=site.id, parent_id=p.id, name=ch, kind="участок", sort_order=i))
        db.flush()

    # Секции — промежуточный уровень древа (зона → секция → альбом-листик):
    # привязываем каждую секцию к её блоку. Идемпотентно (только если zone_id пуст).
    _blocks = {z.name: z for z in db.scalars(
        select(Zone).where(Zone.site_id == site.id)).all()}
    _sec_block = {
        "Секция 1": "Основное здание", "Секция 2": "Основное здание",
        "Секция 3": "Основное здание", "Секция 4": "Основное здание",
        "Подобъект: трибуны": "Подобъекты", "Подобъект: перрон": "Подобъекты",
        "Подобъект: тепловой пункт": "Подобъекты",
    }
    for _sn, _bn in _sec_block.items():
        _sec = sec_by_name.get(_sn)
        _blk = _blocks.get(_bn)
        if _sec and _blk and _sec.zone_id is None:
            _sec.zone_id = _blk.id
    db.flush()

    for name, code in PROJECTS:
        if not db.scalar(select(Project).where(Project.site_id == site.id, Project.name == name)):
            db.add(Project(site_id=site.id, name=name, code=code,
                           start_date=date(2026, 3, 1), end_date=date(2027, 12, 30),
                           description=f"Проект в составе объекта. Код {code}."))
    db.flush()

    org_gen = db.scalar(select(Organization).where(Organization.kind == "general"))
    orgs = list(db.scalars(select(Organization)).all())
    contracts = [
        ("ГП-01/2026", "Генподряд на строительство аэровокзального комплекса", 0),
        ("СБ-04/2026", "Субподряд: арматурные и бетонные работы (секции 1–2)", 1),
        ("СБ-07/2026", "Субподряд: монтаж металлоконструкций покрытия", 2),
    ]
    for number, subject, oi in contracts:
        if not db.scalar(select(Contract).where(Contract.site_id == site.id, Contract.number == number)):
            org = orgs[oi] if oi < len(orgs) else org_gen
            db.add(Contract(
                site_id=site.id, number=number, subject=subject,
                project_id=db.scalar(select(Project.id).where(Project.site_id == site.id)
                                     .order_by(Project.id).limit(1)),
                organization_id=org.id if org else None,
                signed_at=date(2026, 2, 20), valid_until=date(2027, 12, 30),
                note="Финансовый учёт не ведётся — только справочные поля (по ТЗ).",
            ))
    db.commit()
    return {
        "site": site.id,
        "sections": db.scalar(select(func.count(Section.id))),
        "zones": db.scalar(select(func.count(Zone.id))),
        "projects": db.scalar(select(func.count(Project.id))),
        "contracts": db.scalar(select(func.count(Contract.id))),
    }


def seed_machinery(db: Session) -> dict:
    types = list(db.scalars(select(MachineryType)).all())
    orgs = list(db.scalars(select(Organization)).all())
    for i, plate in enumerate(PLATES):
        if db.scalar(select(Machinery).where(Machinery.plate_number == plate)):
            continue
        db.add(Machinery(
            machinery_type_id=types[i % len(types)].id if types else None,
            organization_id=orgs[i % len(orgs)].id if orgs else None,
            plate_number=plate, model=MODELS[i % len(MODELS)],
            inventory_number=f"ИНВ-{1000 + i}",
        ))
    db.commit()
    return {"machinery": db.scalar(select(func.count(Machinery.id)))}


def bootstrap_admin(db: Session, out_dir=None) -> dict:
    """Первый администратор со случайным паролем (DEMO_USERS=0).

    Пароль печатается в лог запуска ОДИН раз и сохраняется в файл
    initial_admin_password.txt рядом с БД (права 600). Учётка требует смены
    пароля при первом входе (must_change_password).
    """
    import pathlib
    import secrets

    u = db.scalar(select(User).where(User.username == "admin"))
    if u:
        return {"users": 0, "admin": "уже существует"}
    password = secrets.token_urlsafe(12)
    u = User(username="admin", password_hash=hash_password(password),
             full_name="Администратор системы", role="admin",
             must_change_password=True, language="ru")
    db.add(u)
    db.commit()
    where = "только в логе запуска"
    try:
        if out_dir is None:
            url = settings.database_url
            if url.startswith("sqlite"):
                p = url.split("///")[-1]
                out_dir = pathlib.Path(p).parent if p and p != ":memory:" else pathlib.Path("data")
            else:
                out_dir = pathlib.Path("data")
        out_dir = pathlib.Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        f = out_dir / "initial_admin_password.txt"
        f.write_text(f"admin {password}\n", encoding="utf-8")
        f.chmod(0o600)
        where = str(f)
    except Exception:  # noqa: BLE001 - файл не критичен, пароль уже в логе
        pass
    print(f"!! Создан администратор: admin / {password}")
    print(f"!! Файл пароля: {where}. Смените пароль при первом входе и удалите файл.")
    return {"users": 1, "admin": "bootstrap"}


def seed_users(db: Session) -> dict:
    """18 работников бригад + учётные записи (демо-доступы).

    DEMO_USERS=0 (прод): демо-учётки не создаются — вместо них один
    bootstrap-администратор со случайным паролем и принудительной сменой.
    """
    if not settings.demo_users:
        info = bootstrap_admin(db)
        return {"users": info.get("users", 0),
                "demo_users": "отключено (DEMO_USERS=0), создан только администратор"}
    specs = list(db.scalars(select(Speciality)).all())
    positions = list(db.scalars(select(Position).where(Position.kind == "worker")).all())
    orgs = list(db.scalars(select(Organization)).all())
    brigadiers: list[Worker] = []
    workers_all = list(db.scalars(select(Worker).where(Worker.source == "import")).all())

    # 18 «активных» работников бригад прорабов — берём из базы персонала
    for i, w in enumerate(workers_all[:18]):
        if specs:
            w.speciality_id = specs[i % len(specs)].id
        if positions:
            w.position_id = positions[i % len(positions)].id
        if orgs:
            w.organization_id = orgs[i % len(orgs)].id
        if not w.personnel_number:
            w.personnel_number = f"Т-{1000 + i}"
        brigadiers.append(w)
    db.flush()

    sections = {s.name: s for s in db.scalars(select(Section)).all()}
    deleted_logins = {a.detail.get("username") for a in db.scalars(
        select(AuditLog).where(AuditLog.action == "user_delete")) if isinstance(a.detail, dict)}
    created = 0
    for username, full_name, role, position, code, section_name in USERS:
        u = db.scalar(select(User).where(User.username == username))
        if u is None and username in deleted_logins:
            continue
        worker = None
        if role == "foreman" and brigadiers:
            worker = brigadiers[len(brigadiers) - 1 - created % len(brigadiers)]
        if not u:
            u = User(
                username=username, password_hash=hash_password(DEMO_PASSWORD),
                full_name=full_name, role=role, position=position,
                organization_id=(orgs[0].id if orgs else None),
                worker_id=worker.id if worker else None,
                section_id=sections[section_name].id if section_name in sections else None,
                language="kk" if username == "prorab2" else "ru",
                ui_mode="simple" if role == "foreman" else "detailed",
                code=code,
            )
            db.add(u)
            created += 1
        else:
            u.is_active = True
            if not u.code and code:
                u.code = code
    db.commit()
    return {"users": db.scalar(select(func.count(User.id))), "created": created,
            "workers": db.scalar(select(func.count(Worker.id)))}


def seed_demo_data(db: Session, days: int = 7) -> dict:
    """Операционные демо-данные: факты за неделю, отправленные отчёты, уведомления.

    Создаются только при DEMO_DATA=1 (боевая база остаётся чистой).
    """
    site = db.scalar(select(Site))
    if not site:
        return {"skipped": "нет объекта"}
    foremen = list(db.scalars(select(User).where(User.role == "foreman", User.is_active.is_(True),
                                                  User.is_deleted.is_not(True))).all())
    work_types = list(db.scalars(select(WorkType).where(WorkType.is_active.is_(True))).all())
    sections = list(db.scalars(select(Section)).all())
    albums = list(db.scalars(select(DrawingAlbum)).all())
    zones = list(db.scalars(select(Zone).where(Zone.parent_id.is_not(None))).all())
    machinery = list(db.scalars(select(Machinery)).all())
    workers = list(db.scalars(select(Worker).where(Worker.is_active.is_(True)).limit(60)).all())
    rebar_positions = list(db.scalars(select(RebarPosition).limit(200)).all())
    project = db.scalar(select(Project).where(Project.site_id == site.id))
    contract = db.scalar(select(Contract).where(Contract.site_id == site.id))
    if not (foremen and work_types and workers):
        return {"skipped": "недостаточно справочников"}

    # Демо-ведомость объёмов работ по альбомам (детерминированно, если ещё пуста).
    # Позиции: вид работы + объём по РД; «факт» считается из WorkFact агрегацией.
    if albums and not db.scalar(select(AlbumWorkItem.id)):
        wt_by_id = {w.id: w for w in work_types}
        demo_boq = [
            (4, 120.0, "Бетонная подготовка В15"),
            (6, 8.5, "Арматурные каркасы"),
            (7, 340.0, "Основной объём бетонирования"),
            (5, 950.0, None),
        ]
        for a in albums[:3]:
            for i, (wtid, vol, note) in enumerate(demo_boq):
                wt = wt_by_id.get(wtid)
                if wt:
                    db.add(AlbumWorkItem(album_id=a.id, work_type_id=wtid,
                                         unit_id=wt.unit_id, planned_volume=vol,
                                         note=note, sort_order=i))
        db.flush()

    today = date.today()
    facts = reports = 0
    for d in range(days, 0, -1):
        day = today - timedelta(days=d)
        for shift in ("day", "night"):
            for fi, f in enumerate(foremen):
                if fi % 2 and d % 3 == 0:
                    continue  # не каждый прораб отчитывается каждую смену
                plan_exists = db.scalar(select(ShiftReport.id).where(
                    ShiftReport.foreman_id == f.id, ShiftReport.report_date == day,
                    ShiftReport.shift == shift))
                if plan_exists:
                    continue
                rep = ShiftReport(
                    site_id=site.id, project_id=project.id if project else None,
                    contract_id=contract.id if contract else None,
                    foreman_id=f.id, report_date=day, shift=shift,
                    weather=RND.choice(["ясно", "облачно", "пасмурно", "дождь", "снег"]),
                    temperature_min=RND.uniform(-6, 8), temperature_max=RND.uniform(4, 21),
                    rollcall_at=datetime.combine(day, time(8 if shift == "day" else 20)) + timedelta(minutes=5),
                    started_at=datetime.combine(day, time(8 if shift == "day" else 20)),
                    status="submitted",
                    submitted_at=datetime.combine(day, time(8 if shift == "day" else 20, )) + timedelta(hours=11),
                    signature={"name": f.full_name, "role": "Прораб",
                               "signed_at": (datetime.combine(day, time(19, 45))).isoformat()},
                )
                db.add(rep)
                db.flush()
                reports += 1

                # перекличка: бригада 8–16 человек
                brigade = RND.sample(workers, k=min(len(workers), RND.randint(8, 16)))
                sec = RND.choice(sections) if sections else None
                alb = RND.choice(albums) if albums else None
                roll_ids = []
                for w in brigade:
                    present = RND.random() > 0.12
                    rc = ShiftRollcall(
                        report_id=rep.id, worker_id=w.id, present=present,
                        absence_reason=None if present else RND.choice(["болезнь", "отгул", "неявка"]),
                        hours=RND.choice([8, 10, 11, 12]) if present else 0,
                        section_id=sec.id if sec else None, album_id=alb.id if alb else None,
                    )
                    db.add(rc)
                    db.flush()
                    roll_ids.append(rc.id)

                # работы: 2–6 позиций
                n_works = RND.randint(2, 6)
                chosen = RND.sample(work_types, k=min(len(work_types), n_works))
                for no, wt in enumerate(chosen, start=1):
                    vol = round(RND.uniform(2, 180), 2)
                    fact = WorkFact(
                        site_id=site.id, project_id=project.id if project else None,
                        work_type_id=wt.id, foreman_id=f.id, fact_date=day, shift=shift,
                        section_id=sec.id if sec else None, album_id=alb.id if alb else None,
                        zone_id=RND.choice(zones).id if zones else None,
                        volume=vol,
                        status=RND.choice(["done", "accepted", "in_progress"]),
                        is_hidden=bool(wt.is_hidden), weather=rep.weather,
                        temperature=rep.temperature_max,
                        report_id=rep.id, source="manual",
                        client_uid=f"demo:{f.id}:{day}:{shift}:{wt.id}",
                    )
                    db.add(fact)
                    db.flush()
                    facts += 1

                    # исполнители работы
                    for w in RND.sample(brigade, k=min(len(brigade), RND.randint(3, 8))):
                        db.add(FactWorker(fact_id=fact.id, worker_id=w.id,
                                          hours=RND.choice([4, 6, 8]), attendance="present"))
                    # техника
                    if RND.random() > 0.45:
                        m = RND.choice(machinery) if machinery else None
                        if m:
                            db.add(FactMachinery(fact_id=fact.id, machinery_id=m.id,
                                                 hours_work=round(RND.uniform(1, 9), 1),
                                                 hours_idle=round(RND.uniform(0, 2), 1),
                                                 idle_reason=RND.choice([None, "ожидание бетона", "ТО"])))
                    # арматурные позиции
                    if wt.is_rebar and rebar_positions:
                        total_w = 0.0
                        for pos in RND.sample(rebar_positions, k=RND.randint(1, 3)):
                            cnt = RND.randint(4, 60)
                            weight = round(cnt * (pos.length or 1) * (pos.weight_per_meter or 1), 1)
                            total_w += weight
                            db.add(FactRebarItem(fact_id=fact.id, position_id=pos.id, count=cnt,
                                                 weight=weight))
                            pos.installed_weight = round((pos.installed_weight or 0) + weight, 3)
                        fact.volume = round(total_w / 1000, 3)  # т
                        db.flush()

                    item = ShiftWorkItem(
                        report_id=rep.id, work_type_id=wt.id, fact_id=fact.id,
                        section_id=fact.section_id, album_id=fact.album_id, zone_id=fact.zone_id,
                        volume=fact.volume,
                        status=fact.status, is_hidden=fact.is_hidden,
                        hours=RND.choice([8, 10, 12]), sort_order=no,
                    )
                    db.add(item)
                    db.flush()
                    for w in RND.sample(brigade, k=min(len(brigade), RND.randint(3, 8))):
                        db.add(ShiftWorkWorker(work_item_id=item.id, worker_id=w.id,
                                               hours=RND.choice([2, 4, 6])))
                    if wt.is_rebar:
                        for ri in db.scalars(select(FactRebarItem).where(FactRebarItem.fact_id == fact.id)).all():
                            db.add(ShiftWorkRebarItem(work_item_id=item.id, position_id=ri.position_id,
                                                      count=ri.count, weight=ri.weight))

                # техника в отчёте
                for m in RND.sample(machinery, k=min(len(machinery), RND.randint(1, 3))) if machinery else []:
                    db.add(ShiftMachineryItem(report_id=rep.id, machinery_id=m.id,
                                              hours_work=round(RND.uniform(2, 10), 1),
                                              hours_idle=round(RND.uniform(0, 2), 1)))
    db.commit()

    # проверки офисом и возвраты
    submitted = list(db.scalars(select(ShiftReport).where(ShiftReport.status == "submitted")).all())
    office = db.scalar(select(User).where(User.role == "engineer"))
    for i, r in enumerate(submitted):
        if i % 5 == 4 and office:
            r.status = "returned"
            r.returned_at = utcnow()
            r.returned_by_id = office.id
            r.return_count = 1
            r.return_reason = "Расхождение объёмов бетонирования со сводом — уточнить"
            db.add(Notification(user_id=r.foreman_id, kind="report_returned",
                                title="Отчёт возвращён на доработку",
                                body=f"{r.report_date:%d.%m.%Y} ({r.shift}): {r.return_reason}",
                                link=f"/reports/{r.id}"))
        elif i % 3 == 0:
            r.status = "verified"
            r.verified_at = utcnow()
            r.verified_by_id = office.id if office else None
            r.office_signature = {"name": office.full_name if office else "Инженер ПТО",
                                  "role": "Инженер", "signed_at": utcnow().isoformat()}
    db.commit()

    # уведомления о сроках
    for f in foremen:
        db.add(Notification(user_id=f.id, kind="deadline",
                            title="Напоминание: сроки отчётности",
                            body="Отчёт за дневную смену — до 20:00, за ночную — до 08:30.",
                            link="/daily-report"))
    if office:
        db.add(Notification(user_id=office.id, kind="info", title="Утренняя численность",
                            body="Проверьте утреннюю численность на странице «Численность».",
                            link="/headcount"))
    db.commit()
    return {"reports": reports, "facts": facts,
            "notifications": db.scalar(select(func.count(Notification.id)))}


def seed_all(db: Session) -> dict:
    out: dict = {}
    out.update(seed_refs(db))
    out.update(seed_structure(db))
    out.update(seed_machinery(db))
    out["staff"] = load_staff(db)
    out.update(seed_users(db))
    # Демо-контент (альбомы РД, арматура, цех, бетон) и операционные данные
    # (факты/сменные отчёты) создаются ТОЛЬКО при DEMO_DATA=1.
    # В проде (DEMO_DATA=0) БД остаётся чистой: структура + справочники + пользователи.
    if settings.demo_data:
        out["concrete"] = load_concrete(db)
        out["rebar"] = load_rebar(db)
        out["shop"] = load_shop(db)
        out["demo"] = seed_demo_data(db)
    else:
        out["concrete"] = out["rebar"] = out["shop"] = \
            "отключено (DEMO_DATA=1 для демо-контента)"
        out["demo"] = "отключено (DEMO_DATA=1 для операционных демо-данных)"

    from .services.concrete import recalc_poured
    out["concrete_progress"] = recalc_poured(db)   # «уложено» из фактов бетонных работ
    from .services.project_model_seed import ensure_project_model
    out["project_model"] = ensure_project_model(db)
    db.commit()
    return out


def main() -> None:
    init_db()
    with SessionLocal() as db:
        empty = (db.scalar(select(func.count(User.id))) or 0) == 0
        stats = seed_all(db)
        print("=== Наполнение базы ===")
        for k, v in stats.items():
            print(f"  {k}: {v}")
        if not empty:
            print("(база не была пустой — запуск идемпотентный)")


if __name__ == "__main__":
    main()
