import Foundation
import SecretaryCore

/// 一个日程里 App 记下的东西：EventKit 的 `EKEvent` 拆成普通的值（iPhone 上由 `EventKitSource` 填）。
/// 拆开是为了在 Mac 上测试、出样例时，和 iPhone 走同一段拼记录的代码。枚举值是 EventKit 的原始数字。
struct EventFacts: Sendable {
    struct Person: Sendable {
        var name: String?
        var url: String
        var status, role, type: Int
        var isMe: Bool
    }

    struct Weekday: Sendable {
        var weekday, week: Int
    }

    struct Rule: Sendable {
        var frequency, interval, firstWeekday: Int
        var weekdays: [Weekday]? = nil
        var monthDays, months, yearWeeks, yearDays, positions: [Int]?
        var untilMs: Int? = nil
        var count: Int? = nil
    }

    struct Alarm: Sendable {
        var atMs: Int?
        var beforeS: Double
    }

    var itemID: String
    /// 有重复规则，或者是从重复的日程里单独改过的那一次。
    var recurring: Bool
    var detached: Bool
    /// 这一次原定的开始时间。
    var occurrenceMs: Int
    var startMs, endMs: Int
    var title, place, note: String
    var calendar, calendarID, account: String
    /// 他自己能不能改这个日历里的日程（`CalendarItem.editable`）。
    var editable: Bool
    var allDay: Bool
    var status: Int
    /// -1：这个日历不分忙闲。
    var availability: Int
    var eventID: String
    var externalID, url, timeZone: String?
    var createdMs, modifiedMs: Int?
    var organizer: Person?
    var attendees: [Person] = []
    var rules: [Rule] = []
    var alarms: [Alarm] = []
    var placeLat, placeLon: Double?
}

extension CalendarItem {
    /// 不重复的日程用日程的编号；重复的再加上这一次原定的开始时间（改到别的时间也不变）。
    /// 时区差按日程自己的时区算；全天的、不带时区的为 nil。
    ///
    /// 全天的日程说的是哪一天，不是哪个时刻：手机换了时区，系统给的起止时刻跟着变，日子不变。所以日子另写在 `start_day`、
    /// `end_day`（最后一天，含），重复的那一次也用原定的日子编号。`tz`：手机现在的时区（系统照它给起止时刻）。
    init(_ e: EventFacts, in tz: TimeZone) {
        var p: [String: JSONValue] = [
            "title": .string(e.title), "place": .string(e.place), "note": .string(e.note),
            "calendar": .string(e.calendar), "calendar_id": .string(e.calendarID), "account": .string(e.account),
            "all_day": .bool(e.allDay),
            "status": .string(Self.name(e.status, ["none", "confirmed", "tentative", "canceled"])),
            "availability": .string(e.availability == -1 ? "not_supported"
                                    : Self.name(e.availability, ["busy", "free", "tentative", "unavailable"])),
            "event_id": .string(e.eventID),
            "occurrence_ms": .number(Double(e.occurrenceMs)),
            "detached": .bool(e.detached),
        ]
        if let id = e.externalID { p["external_id"] = .string(id) }
        if let url = e.url { p["url"] = .string(url) }
        if let tz = e.timeZone { p["time_zone"] = .string(tz) }
        if let ms = e.createdMs { p["created_ms"] = .number(Double(ms)) }
        if let ms = e.modifiedMs { p["modified_ms"] = .number(Double(ms)) }
        if let o = e.organizer { p["organizer"] = Self.person(o) }
        // 系统每次给的先后不一定一样：排好再写，不然人没变也会当成改过。
        let people = e.attendees.sorted { ($0.url, $0.name ?? "") < ($1.url, $1.name ?? "") }
        if !people.isEmpty { p["attendees"] = .array(people.map(Self.person)) }
        if !e.rules.isEmpty { p["recurrence"] = .array(e.rules.map(Self.rule)) }
        if !e.alarms.isEmpty {
            p["alarms"] = .array(e.alarms.map { a in
                a.atMs.map { ["at_ms": .number(Double($0))] } ?? ["before_s": .number(a.beforeS)]
            })
        }
        if let lat = e.placeLat, let lon = e.placeLon {
            p["place_lat"] = .number(lat)
            p["place_lon"] = .number(lon)
        }
        if e.allDay {
            p["start_day"] = .string(Self.day(e.startMs, in: tz))
            // 系统给的结束是最后一天的 23:59:59；写成第二天 0 点的也算到前一天。
            p["end_day"] = .string(Self.day(max(e.startMs, e.endMs - 1), in: tz))
        }
        let offset = e.timeZone.flatMap(TimeZone.init(identifier:)).map { $0.secondsFromGMT(for: Date(ms: e.startMs)) / 60 }
        let occurrence = e.allDay ? Self.day(e.occurrenceMs, in: tz) : String(e.occurrenceMs)
        self.init(extID: e.recurring ? "\(e.itemID)|\(occurrence)" : e.itemID, startMs: e.startMs, endMs: e.endMs,
                  tzOffsetMin: offset, calendarID: e.calendarID, editable: e.editable, externalID: e.externalID ?? e.itemID,
                  payload: .object(p))
    }

    /// 这一刻在 `tz` 是哪一天：`2026-12-25`。总是公历，不跟着手机设的历法走。
    static func day(_ ms: Int, in tz: TimeZone) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = tz
        let d = calendar.dateComponents([.year, .month, .day], from: Date(ms: ms))
        return String(format: "%04d-%02d-%02d", d.year!, d.month!, d.day!)
    }

    /// 系统的枚举值 → 名字；以后新加的值写数字。
    static func name(_ raw: Int, _ names: [String]) -> String {
        names.indices.contains(raw) ? names[raw] : String(raw)
    }

    static func person(_ p: EventFacts.Person) -> JSONValue {
        [
            "name": .string(p.name ?? ""),
            "url": .string(p.url),
            "status": .string(name(p.status, ["unknown", "pending", "accepted", "declined", "tentative", "delegated",
                                              "completed", "in_process"])),
            "role": .string(name(p.role, ["unknown", "required", "optional", "chair", "non_participant"])),
            "type": .string(name(p.type, ["unknown", "person", "room", "resource", "group"])),
            "me": .bool(p.isMe),
        ]
    }

    static func rule(_ r: EventFacts.Rule) -> JSONValue {
        var o: [String: JSONValue] = [
            "frequency": .string(name(r.frequency, ["daily", "weekly", "monthly", "yearly"])),
            "interval": .number(Double(r.interval)),
            "first_weekday": .number(Double(r.firstWeekday)),
        ]
        if let days = r.weekdays {
            o["weekdays"] = .array(days.map { ["weekday": .number(Double($0.weekday)), "week": .number(Double($0.week))] })
        }
        for (key, list) in [("month_days", r.monthDays), ("months", r.months), ("year_weeks", r.yearWeeks),
                            ("year_days", r.yearDays), ("positions", r.positions)] {
            if let list { o[key] = .array(list.map { .number(Double($0)) }) }
        }
        if let ms = r.untilMs { o["until_ms"] = .number(Double(ms)) }
        if let n = r.count { o["count"] = .number(Double(n)) }
        return .object(o)
    }
}
