#if os(iOS)
import EventKit
import Foundation
import SecretaryCore

/// 日历：全部日历里的日程，重复的日程每次一条。EventKit 一次最多查 4 年，分段查。
/// 生日日历不读：它是通讯录算出来的（通讯录以后单独采）。
public final class EventKitSource: CalendarSource, @unchecked Sendable {
    let store = EKEventStore()
    static let window: TimeInterval = 4 * 365 * 24 * 3600

    public init() {}

    public func authorization() async -> CollectAuth {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .notDetermined: .notAsked
        case .fullAccess: .allowed
        default: .denied
        }
    }

    public func requestAuthorization() async throws {
        _ = try await store.requestFullAccessToEvents()
    }

    public func events(fromMs: Int, toMs: Int) async throws -> [CalendarItem] {
        let calendars = store.calendars(for: .event).filter { $0.type != .birthday }
        guard !calendars.isEmpty else { return [] }
        var items: [String: CalendarItem] = [:]
        var start = Date(ms: fromMs)
        let end = Date(ms: toMs)
        while start < end {
            let stop = min(start.addingTimeInterval(Self.window), end)
            for e in store.events(matching: store.predicateForEvents(withStart: start, end: stop, calendars: calendars)) {
                let item = Self.item(e)
                items[item.extID] = item   // 跨两段的日程两段都查得到
            }
            start = stop
        }
        return items.values.sorted { $0.startMs < $1.startMs }
    }

    /// 不重复的日程用日程的编号；重复的再加上这一次原定的开始时间（改到别的时间也不变）。
    static func item(_ e: EKEvent) -> CalendarItem {
        let recurring = e.hasRecurrenceRules || e.isDetached
        let extID = recurring ? "\(e.calendarItemIdentifier)|\(e.occurrenceDate.ms)" : e.calendarItemIdentifier
        var p: [String: JSONValue] = [
            "title": .string(e.title ?? ""),
            "place": .string(e.location ?? ""),
            "note": .string(e.notes ?? ""),
            "calendar": .string(e.calendar.title),
            "calendar_id": .string(e.calendar.calendarIdentifier),
            "account": .string(e.calendar.source.title),
            "all_day": .bool(e.isAllDay),
            "status": .string(name(e.status.rawValue, ["none", "confirmed", "tentative", "canceled"])),
            "availability": .string(e.availability == .notSupported ? "not_supported"
                                    : name(e.availability.rawValue, ["busy", "free", "tentative", "unavailable"])),
            "event_id": .string(e.eventIdentifier ?? ""),
            "occurrence_ms": .number(Double(e.occurrenceDate.ms)),
            "detached": .bool(e.isDetached),
        ]
        if let id = e.calendarItemExternalIdentifier { p["external_id"] = .string(id) }
        if let url = e.url { p["url"] = .string(url.absoluteString) }
        if let tz = e.timeZone { p["time_zone"] = .string(tz.identifier) }
        if let d = e.creationDate { p["created_ms"] = .number(Double(d.ms)) }
        if let d = e.lastModifiedDate { p["modified_ms"] = .number(Double(d.ms)) }
        if let o = e.organizer { p["organizer"] = person(o) }
        if let a = e.attendees, !a.isEmpty { p["attendees"] = .array(a.map(person)) }
        if let rules = e.recurrenceRules, !rules.isEmpty { p["recurrence"] = .array(rules.map(rule)) }
        if let alarms = e.alarms, !alarms.isEmpty {
            p["alarms"] = .array(alarms.map { a in
                a.absoluteDate.map { ["at_ms": .number(Double($0.ms))] } ?? ["before_s": .number(-a.relativeOffset)]
            })
        }
        if let geo = e.structuredLocation?.geoLocation {
            p["place_lat"] = .number(geo.coordinate.latitude)
            p["place_lon"] = .number(geo.coordinate.longitude)
        }
        let tz = e.timeZone.map { $0.secondsFromGMT(for: e.startDate) / 60 }
        return CalendarItem(extID: extID, startMs: e.startDate.ms, endMs: e.endDate.ms, tzOffsetMin: tz, payload: .object(p))
    }

    /// 系统的枚举值 → 名字；以后新加的值写数字。
    static func name(_ raw: Int, _ names: [String]) -> String {
        names.indices.contains(raw) ? names[raw] : String(raw)
    }

    static func person(_ p: EKParticipant) -> JSONValue {
        [
            "name": .string(p.name ?? ""),
            "url": .string(p.url.absoluteString),
            "status": .string(name(p.participantStatus.rawValue,
                                    ["unknown", "pending", "accepted", "declined", "tentative", "delegated", "completed", "in_process"])),
            "role": .string(name(p.participantRole.rawValue, ["unknown", "required", "optional", "chair", "non_participant"])),
            "type": .string(name(p.participantType.rawValue, ["unknown", "person", "room", "resource", "group"])),
            "me": .bool(p.isCurrentUser),
        ]
    }

    static func rule(_ r: EKRecurrenceRule) -> JSONValue {
        var o: [String: JSONValue] = [
            "frequency": .string(name(r.frequency.rawValue, ["daily", "weekly", "monthly", "yearly"])),
            "interval": .number(Double(r.interval)),
            "first_weekday": .number(Double(r.firstDayOfTheWeek)),
        ]
        if let days = r.daysOfTheWeek {
            o["weekdays"] = .array(days.map { ["weekday": .number(Double($0.dayOfTheWeek.rawValue)), "week": .number(Double($0.weekNumber))] })
        }
        for (key, list) in [("month_days", r.daysOfTheMonth), ("months", r.monthsOfTheYear), ("year_weeks", r.weeksOfTheYear),
                            ("year_days", r.daysOfTheYear), ("positions", r.setPositions)] {
            if let list { o[key] = .array(list.map { .number($0.doubleValue) }) }
        }
        if let end = r.recurrenceEnd {
            if let d = end.endDate { o["until_ms"] = .number(Double(d.ms)) } else { o["count"] = .number(Double(end.occurrenceCount)) }
        }
        return .object(o)
    }

    #if targetEnvironment(simulator)
    /// 模拟器里验证用：往默认日历里放三个编的日程（已经放过就不放）。
    public func seedForSimulator() throws {
        let calendar = store.defaultCalendarForNewEvents!
        let today = Calendar.current.startOfDay(for: Date())
        let existing = store.events(matching: store.predicateForEvents(withStart: today.addingTimeInterval(-86_400),
                                                                       end: today.addingTimeInterval(8 * 86_400), calendars: nil))
        guard !existing.contains(where: { $0.title == "编的：周会" }) else { return }
        for (title, place, day, hour, weekly) in [("编的：周会", "三楼会议室", 1, 10, true), ("编的：看牙", "示例诊所", 3, 15, false),
                                                  ("编的：交房租", "", 6, 9, false)] {
            let e = EKEvent(eventStore: store)
            e.calendar = calendar
            e.title = title
            e.location = place
            e.startDate = today.addingTimeInterval(Double(day) * 86_400 + Double(hour) * 3600)
            e.endDate = e.startDate.addingTimeInterval(3600)
            if weekly { e.addRecurrenceRule(EKRecurrenceRule(recurrenceWith: .weekly, interval: 1, end: EKRecurrenceEnd(occurrenceCount: 4))) }
            try store.save(e, span: .futureEvents, commit: false)
        }
        try store.commit()
    }
    #endif
}
#endif
