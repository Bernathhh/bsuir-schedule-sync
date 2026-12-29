import datetime
import requests
import pytz
from fastapi import FastAPI, Response
from icalendar import Calendar, Event

app = FastAPI(title="BSUIR Calendar Sync")
TIMEZONE = pytz.timezone("Europe/Minsk")

DAY_MAP = {
    "Понедельник": 0, "Вторник": 1, "Среда": 2,
    "Четверг": 3, "Пятница": 4, "Суббота": 5
}

def parse_bsuir_date(value):
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def build_event(group: str, subgroup: int, day_date: datetime.date, lesson: dict, week_num=None, is_exam: bool = False):
    sub = lesson.get("numSubgroup", 0)
    if sub not in (0, subgroup):
        return None

    l_type = (lesson.get("lessonTypeAbbrev") or "").strip().upper()

    start_t = lesson.get("startLessonTime")
    end_t = lesson.get("endLessonTime")
    if not start_t:
        return None

    sh, sm = map(int, start_t.split(":"))
    start_dt = TIMEZONE.localize(datetime.datetime.combine(day_date, datetime.time(sh, sm)))
    if end_t:
        eh, em = map(int, end_t.split(":"))
        end_dt = TIMEZONE.localize(datetime.datetime.combine(day_date, datetime.time(eh, em)))
    else:
        end_dt = start_dt + datetime.timedelta(hours=2)

    subject = lesson.get("subject") or "Занятие"
    auds = ", ".join(lesson.get("auditories") or [])

    full_teachers = []
    for t in (lesson.get("employees") or []):
        last_name = (t.get("lastName") or "").strip()
        first_name = (t.get("firstName") or "").strip()
        middle_name = (t.get("middleName") or "").strip()

        full_name = f"{last_name} {first_name} {middle_name}".strip()
        if full_name:
            full_teachers.append(full_name)

    event = Event()

    if is_exam and l_type:
        summary = f"[{l_type.capitalize()}] {subject}"
    else:
        summary = subject
    if auds:
        summary += f" ({auds})"

    event.add("summary", summary)
    event.add("dtstart", start_dt)
    event.add("dtend", end_dt)

    clean_subj = "".join(c for c in subject if c.isalnum())[:10]
    uid_suffix = f"_{l_type}" if is_exam and l_type else ""
    event.add("uid", f"{group}_{sub}_{day_date}_{sh}{sm}_{clean_subj}{uid_suffix}@bsuir")

    desc = [f"Тип: {l_type}", f"Предмет: {subject}"]
    if full_teachers:
        desc.append(f"Преподаватель: {', '.join(full_teachers)}")
    desc.append(f"Подгруппа: {sub if sub != 0 else 'Вся группа'}")
    if week_num is not None:
        desc.append(f"Неделя: {week_num}")
    event.add("description", "\n".join(desc))

    if auds:
        event.add("location", f"ауд. {auds}, БГУИР")

    return event


def generate_ics(group: str, subgroup: int, category: str):
    # Номер текущей недели (1..4)
    try:
        cw_res = requests.get("https://iis.bsuir.by/api/v1/schedule/current-week", timeout=5)
        current_week = int(cw_res.text.strip())
    except Exception:
        current_week = 1

    # Загрузка расписания
    url = f"https://iis.bsuir.by/api/v1/schedule?studentGroup={group}"
    resp = requests.get(url, timeout=7)
    res = resp.json() if resp.ok and resp.text.strip() else {}
    schedules = res.get("schedules") or {}
    next_schedules = res.get("nextSchedules") or {}
    exams = res.get("exams") or []
    semester_start = parse_bsuir_date(res.get("startDate"))
    semester_end = parse_bsuir_date(res.get("endDate"))

    cal = Calendar()
    cal.add("prodid", f"-//BSUIR//{group}//RU")
    cal.add("version", "2.0")
    cal.add("x-wr-timezone", "Europe/Minsk")

    today = datetime.datetime.now(TIMEZONE).date()
    monday = today - datetime.timedelta(days=today.weekday())

    def add_schedule_block(schedule_dict, check_semester_bounds: bool):
        if not isinstance(schedule_dict, dict):
            return
        for week_offset in range(16):
            week_start = monday + datetime.timedelta(weeks=week_offset)
            week_num = ((current_week - 1 + week_offset) % 4) + 1

            for day_name, lessons in schedule_dict.items():
                if day_name not in DAY_MAP or not isinstance(lessons, list):
                    continue

                day_date = week_start + datetime.timedelta(days=DAY_MAP[day_name])
                if check_semester_bounds:
                    if semester_start is not None and day_date < semester_start:
                        continue
                    if semester_end is not None and day_date > semester_end:
                        continue

                for lesson in lessons:
                    lesson_date = parse_bsuir_date(lesson.get("dateLesson"))
                    if lesson_date is not None:
                        if day_date != lesson_date:
                            continue
                    elif week_num not in (lesson.get("weekNumber") or []):
                        continue

                    start_date = parse_bsuir_date(lesson.get("startLessonDate"))
                    if start_date is not None and day_date < start_date:
                        continue

                    end_date = parse_bsuir_date(lesson.get("endLessonDate"))
                    if end_date is not None and day_date > end_date:
                        continue

                    l_type = (lesson.get("lessonTypeAbbrev") or "").strip().upper()
                    if category == "lectures" and "ЛК" not in l_type:
                        continue
                    elif category == "labs" and "ЛР" not in l_type:
                        continue
                    elif category == "practicals" and ("ЛК" in l_type or "ЛР" in l_type):
                        continue

                    event = build_event(group, subgroup, day_date, lesson, week_num=week_num)
                    if event is not None:
                        cal.add_component(event)

    if category != "exams":
        add_schedule_block(schedules, check_semester_bounds=True)
        add_schedule_block(next_schedules, check_semester_bounds=False)

    if category in ("exams", "practicals", "all") and isinstance(exams, list):
        for exam in exams:
            exam_date = parse_bsuir_date(exam.get("dateLesson")) or parse_bsuir_date(exam.get("startLessonDate"))
            if exam_date is None or exam_date < today:
                continue
            event = build_event(group, subgroup, exam_date, exam, is_exam=True)
            if event is not None:
                cal.add_component(event)

    return cal.to_ical()

@app.get("/")
def index():
    return {"status": "ok", "message": "BSUIR Calendar API is running"}

@app.get("/schedule/{group}/{subgroup}/{category}.ics")
def schedule_endpoint(group: str, subgroup: int, category: str):
    ics_bytes = generate_ics(group, subgroup, category)
    return Response(content=ics_bytes, media_type="text/calendar")