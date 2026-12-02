"""Ukrainian presentation of protocol values. Identifiers and export schemas stay stable."""

LABELS = {
    "robot_id": "Робот",
    "bid_deadline": "Кінець приймання ставок",
    "correlation_id": "Код пов’язаного запиту",
    "scheduled_at": "Запланований час",
    "battery depleted": "Заряд вичерпано",
    "battery depleted at arrival": "Заряд вичерпано після прибуття",
    "local retreat to pocket": "Відступ у вільну клітину",
    "task/return reserve": "Запас заряду на завдання й повернення",
    "local capacity reselection": "Вибрано іншу станцію з вільним місцем",
    "charger route blocked": "Шлях до станції заблоковано",
    "insufficient movement energy": "Недостатній заряд для переміщення",
    "MAINTENANCE_UNAVAILABLE": "Виїзд на станцію неможливий: робот зупинений або поза мережею",
    "MAINTENANCE_REQUESTED": "Часткова несправність: потрібне обслуговування",
    "MAINTENANCE_STARTED": "Обслуговування на станції розпочато",
    "MAINTENANCE_COMPLETED": "Обслуговування завершено",
    "maintenance": "Повернення на обслуговування",
    "READY": "Готово до запуску",
    "RUNNING": "Триває симуляція",
    "PAUSED": "На паузі",
    "COMPLETED": "Завершено",
    "BLOCKED": "Рух заблоковано",
    "ERROR": "Помилка",
    "STEP_LIMIT": "Досягнуто межі кроків",
    "TIME_LIMIT": "Досягнуто межі часу",
    "NO_SCENARIO": "Сценарій не завантажено",
    "IDLE": "Вільний",
    "MOVING": "Рухається",
    "WORKING": "Виконує завдання",
    "WAITING": "Очікує",
    "CHARGING": "Заряджається",
    "FAILED": "Відмова",
    "OFFLINE": "Поза мережею",
    "CONNECTED": "Є зв’язок",
    "DISCONNECTED": "Зв’язок вимкнено",
    "ONLINE": "На зв’язку",
    "SUSPECTED": "Зв’язок під сумнівом",
    "ASSIGNED": "Призначено",
    "IN_PROGRESS": "Виконується",
    "REMOVED": "Вилучено",
    "charger queue": "Черга на заряджання",
    "charger exit blocked": "Виїзд зі станції заблоковано",
    "no reachable charger": "Немає доступної станції",
    "yield passage": "Пропускає робота у проході",
    "unreachable": "Ціль недосяжна",
    "energy reserve": "Резерв заряду",
    "no safe energy route": "Заряду недостатньо для доступного маршруту",
    "yield hold": "Пропускає іншого робота",
    "robot conflict": "Конфлікт руху роботів",
    "goal/map": "Ціль або карта змінилася",
    "map revision": "Зміна карти",
    "low battery": "Низький заряд",
    "persistent physical blockage; recovery exhausted": "Рух заблоковано після спроб відновлення",
    "TASK_CREATED": "Створено завдання",
    "TASK_ASSIGNED": "Завдання призначено",
    "TASK_STARTED": "Розпочато виконання",
    "TASK_COMPLETED": "Завдання виконано",
    "TASK_REQUEUED": "Завдання повернуто до черги",
    "TASK_FAILED": "Завдання не виконано",
    "ROBOT_STATE_CHANGED": "Змінився стан робота",
    "ROBOT_MOVED": "Робот перемістився",
    "ROUTE_PLANNED": "Маршрут побудовано",
    "MOVEMENT_CONFLICT": "Конфлікт руху",
    "COMMUNICATION_CHANGED": "Змінився стан зв’язку",
    "MESSAGE_SENT": "Повідомлення надіслано",
    "MESSAGE_DELIVERED": "Повідомлення доставлено",
    "MESSAGE_DROPPED": "Повідомлення втрачено",
    "MESSAGE_REJECTED": "Повідомлення відхилено",
    "LINK_DOWN": "Канал зв’язку розірвано",
    "LINK_RESTORED": "Канал зв’язку відновлено",
    "ROBOT_CONNECTED": "Робота підключено",
    "ROBOT_DISCONNECTED": "Робота відключено",
    "PEER_STATE_CHANGED": "Змінився стан сусіда",
    "OWNERSHIP_CHANGED": "Змінився виконавець",
    "SIMULATION_STARTED": "Симуляцію запущено",
    "SIMULATION_PAUSED": "Симуляцію призупинено",
    "SIMULATION_COMPLETED": "Симуляцію завершено",
    "AUCTION_STARTED": "Аукціон розпочато",
    "BID_SUBMITTED": "Ставку подано",
    "BID_RECEIVED": "Ставку отримано",
    "AUCTION_CLOSED": "Аукціон завершено",
    "TASK_AWARDED": "Обрано переможця аукціону",
    "TASK_ACCEPTED": "Завдання прийнято",
    "TASK_RELEASED": "Виконавець звільнив завдання",
    "TASK_REALLOCATED": "Завдання перепризначено",
    "ROBOT_FAILED": "Відмова робота",
    "ROBOT_RESTORED": "Робота відновлено",
    "REPLAN_FAILED": "Не вдалося перебудувати маршрут",
    "ROUTE_REPLANNED": "Маршрут перебудовано",
    "ROUTE_UNREACHABLE": "Ціль недосяжна",
    "LEASE_RENEWED": "Оренду продовжено",
    "LEASE_EXPIRED": "Строк оренди минув",
    "MOVE_INTENT_CREATED": "Запит на переміщення",
    "MOVE_RESERVED": "Переміщення зарезервовано",
    "MOVE_REJECTED": "Переміщення відхилено",
    "ROBOT_WAIT_STARTED": "Робот почав очікування",
    "ROBOT_WAIT_ENDED": "Робот завершив очікування",
    "WAIT_INTERVAL": "Інтервал очікування",
    "EDGE_SWAP_PREVENTED": "Попереджено зустрічний обмін клітинами",
    "DEADLOCK_DETECTED": "Виявлено взаємне блокування",
    "DEADLOCK_RESOLVED": "Взаємне блокування усунено",
    "ROBOT_YIELDED": "Робот поступився дорогою",
    "ROUTE_INVALIDATED": "Маршрут втратив чинність",
    "STARVATION_PREVENTED": "Попереджено тривале очікування",
    "MOTION_BLOCKED": "Рух заблоковано",
    "CHARGER_SELECTED": "Обрано зарядну станцію",
    "CHARGER_REQUESTED": "Запит на заряджання",
    "CHARGER_RESERVED": "Зарядне місце зарезервовано",
    "CHARGER_RELEASED": "Зарядне місце звільнено",
    "CHARGING_STARTED": "Заряджання розпочато",
    "CHARGING_COMPLETED": "Заряджання завершено",
    "CHARGING_INTERVAL": "Інтервал заряджання",
    "BATTERY_LOW": "Низький заряд",
    "BATTERY_CRITICAL": "Критичний заряд",
    "ENERGY_ROUTE_UNSAFE": "Заряду недостатньо для маршруту",
    "ENERGY_FAILURE": "Робот вичерпав заряд",
    "ENERGY_CONSUMED": "Витрачено енергію",
    "OBSTACLE_ADDED": "Перешкоду додано",
    "OBSTACLE_REMOVED": "Перешкоду прибрано",
    "ROBOT_REMOVED": "Робота вилучено",
    "id": "Код",
    "position": "Координати",
    "priority": "Пріоритет",
    "status": "Стан",
    "assigned_robot": "Виконавець",
    "created_at": "Створено, с",
    "service_duration": "Тривалість, с",
    "assigned_at": "Призначено, с",
    "started_at": "Початок, с",
    "completed_at": "Завершено, с",
    "updated_at": "Оновлено, с",
    "attempt_count": "Кількість спроб",
    "version": "Версія",
    "reason": "Причина",
    "from": "Було",
    "to": "Стало",
    "attempt": "Спроба",
    "message_type": "Тип повідомлення",
    "message_id": "Код повідомлення",
    "component": "Компонент",
    "network": "Мережа",
    "agent": "Агент",
    "sender_id": "Відправник",
    "recipient_id": "Одержувач",
    "peer_id": "Сусід",
    "liveness": "Доступність",
    "auction": "Аукціон",
    "bidder": "Учасник",
    "winner": "Переможець",
    "cost": "Вартість",
    "amount": "Витрати",
    "energy": "Енергія",
    "duration": "Тривалість",
    "battery": "Заряд",
    "distance": "Відстань",
    "epoch": "Епоха",
    "state": "Стан",
    "station_id": "Станція",
    "blocking_robot": "Робот на шляху",
    "robot_a": "Перший робот",
    "robot_b": "Другий робот",
    "queued": "У черзі",
    "expires_at": "Чинне до",
    "owner_id": "Виконавець",
    "substep": "Підкрок",
    "map_revision": "Версія карти",
    "path_version": "Версія маршруту",
    "workload": "Навантаження",
    "x": "X",
    "y": "Y",
    "HEARTBEAT": "Сигнал присутності",
    "ROBOT_STATUS": "Стан робота",
    "TASK_ANNOUNCEMENT": "Оголошення завдання",
    "TASK_BID": "Ставка",
    "TASK_AWARD": "Присудження завдання",
    "TASK_ACCEPT": "Прийняття завдання",
    "TASK_REJECT": "Відхилення завдання",
    "TASK_RELEASE": "Звільнення завдання",
    "TASK_COMPLETE": "Завершення завдання",
    "TASK_CANCEL": "Скасування завдання",
    "OWNERSHIP_SYNC": "Узгодження виконавця",
    "OWNERSHIP_GRANT": "Підтвердження повноважень",
    "TERMINAL_VOTE": "Голос за завершення",
    "PACKET_LOSS": "Втрата пакета",
    "OUT_OF_RANGE": "Поза радіусом зв’язку",
    "RECIPIENT_OFFLINE": "Одержувач поза мережею",
    "SENDER_OFFLINE": "Відправник поза мережею",
    "LINK_BLOCKED": "Канал заблоковано",
    "INVALID_RECIPIENT": "Некоректний одержувач",
    "WRONG_SENDER": "Некоректний відправник",
    "WRONG_RUN": "Інший запуск",
    "FUTURE_TIMESTAMP": "Позначка часу в майбутньому",
    "MAILBOX_FULL": "Черга одержувача заповнена",
    "NETWORK_QUEUE_FULL": "Мережева черга заповнена",
    "NO_RECIPIENTS": "Немає одержувачів",
    "SHUTDOWN": "Завершення роботи",
    "STALE": "Застарілий запис",
    "EXPIRED": "Строк дії минув",
    "CONFLICT": "Конфлікт",
    "TERMINAL": "Кінцевий стан",
    "UNKNOWN_TASK": "Невідоме завдання",
    "INVALID_EVIDENCE": "Некоректне підтвердження",
    "OBSTACLE": "Перешкода",
    "VERTEX": "Конфлікт у клітині",
    "EDGE_SWAP": "Зустрічний рух",
    "OCCUPIED": "Клітину зайнято",
    "UNAUTHORIZED": "Немає дозволу",
    "grant_timeout is below the conservative three-hop latency/tick budget": "Часу очікування "
    "голосів може не "
    "вистачити для "
    "трьох пересилань.",
    "renewal_margin may be too short for a request/grant exchange": "Запас часу для поновлення "
    "оренди може бути замалим.",
    "lease_duration does not cover one physical tick": "Оренда коротша за один крок симуляції.",
}


def number_text(value: float, spec: str = ".1f") -> str:
    return format(value, spec).replace(".", ",")


def label(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Так" if value else "Ні"
    if isinstance(value, float):
        return number_text(value, "g")
    text = str(value)
    return LABELS.get(text, text)


def event_details(details: tuple[tuple[str, str | int | float | bool | None], ...]) -> str:
    parts = []
    for key, value in details:
        # Preserve scenario-defined identifiers, including names that resemble enum values.
        translated = (
            label(value)
            if key
            in {"reason", "from", "to", "message_type", "state", "liveness", "component", "status"}
            or not isinstance(value, str)
            else value
        )
        if key == "component" and isinstance(value, str) and value.startswith("protocol:"):
            translated = "Протокол робота " + value.removeprefix("protocol:")
        parts.append(f"{label(key)}: {translated}")
    return " · ".join(parts) or "—"


def error_text(message: str) -> str:
    """Show an actionable message while keeping the original exception for diagnostics."""
    errors = {
        "cannot obstruct a charger": "На зарядній станції не можна ставити перешкоду.",
        "cannot insert obstacle under a robot": "Клітину займає робот. Оберіть вільну клітину.",
        "duplicate runtime task ID": "Таке завдання вже існує. Введіть інший код.",
        "Task destination cannot be a charger slot": (
            "Оберіть для завдання клітину поза зарядною станцією."
        ),
        "service_duration must be > 0.0": "Тривалість виконання має бути більшою за нуль.",
        "Load a scenario first": "Спочатку відкрийте сценарій.",
        "Reset or load a scenario after a runtime error": (
            "Скиньте симуляцію або відкрийте інший сценарій."
        ),
        "Reset or change the scenario before resuming this outcome": (
            "Для продовження скиньте симуляцію або змініть сценарій."
        ),
        "Step requires READY or PAUSED": "Один крок доступний перед запуском і під час паузи.",
        "Command queue is full; wait for the worker": (
            "Черга команд заповнена. Спробуйте ще раз за мить."
        ),
        "Worker stopped; close and reopen the application": (
            "Симуляцію зупинено. Відкрийте застосунок знову."
        ),
        "removed robots cannot be restored in place": (
            "Вилученого робота можна повернути скиданням сценарію."
        ),
        "failed robot requires ROBOT_RESTORE, not RECONNECT": (
            "Спочатку відновіть несправного робота."
        ),
        "unsupported scenario format_version": "Ця версія формату сценарію не підтримується.",
    }
    if message in errors:
        return errors[message]
    if message and ("А" <= message[0] <= "я" or message[0] in "ІіЇїЄєҐґ"):
        return message
    if message.startswith("output must be a new or empty directory: "):
        return "Для експорту CSV оберіть нову або порожню теку."
    if "No such file or directory" in message:
        return "Файл або тека не існує. Перевірте шлях."
    if "Permission denied" in message:
        return "Бракує прав доступу до файлу або теки."
    if message.startswith("cell ") and message.endswith((" is obstructed", " is outside the grid")):
        return (
            f"Клітина {message.split(' is ')[0][5:]} недоступна. Оберіть вільну клітину на карті."
        )
    if " field" in message and ": " in message:
        return "Перевірте поля сценарію: " + message.split(": ", 1)[1]
    return "Не вдалося виконати дію. Технічні подробиці доступні в меню «Довідка»."
