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
    init(_ e: EventFacts) {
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
        if !e.attendees.isEmpty { p["attendees"] = .array(e.attendees.map(Self.person)) }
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
        let tz = e.timeZone.flatMap(TimeZone.init(identifier:)).map { $0.secondsFromGMT(for: Date(ms: e.startMs)) / 60 }
        self.init(extID: e.recurring ? "\(e.itemID)|\(e.occurrenceMs)" : e.itemID, startMs: e.startMs, endMs: e.endMs,
                  tzOffsetMin: tz, payload: .object(p))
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
