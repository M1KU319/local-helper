#if os(iOS)
import EventKit
import Foundation
import SecretaryCore

/// 日历：全部日历里的日程，重复的日程每次一条。EventKit 一次最多查 4 年，分段查。
/// 一个日程先拆成 `EventFacts`，再按 `CalendarItem.init(_:in:)` 拼成记录（和 Mac 上的测试、样例同一段代码）。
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
        guard !calendars.isEmpty else { throw CollectError.noCalendars }
        var items: [String: CalendarItem] = [:]
        var start = Date(ms: fromMs)
        let end = Date(ms: toMs), tz = TimeZone.current
        while start < end {
            let stop = min(start.addingTimeInterval(Self.window), end)
            for e in store.events(matching: store.predicateForEvents(withStart: start, end: stop, calendars: calendars)) {
                let item = Self.item(e, in: tz)
                items[item.extID] = item   // 跨两段的日程两段都查得到
            }
            start = stop
        }
        return items.values.sorted { $0.startMs < $1.startMs }
    }

    static func item(_ e: EKEvent, in tz: TimeZone) -> CalendarItem {
        CalendarItem(EventFacts(
            itemID: e.calendarItemIdentifier, recurring: e.hasRecurrenceRules || e.isDetached, detached: e.isDetached,
            occurrenceMs: e.occurrenceDate.ms, startMs: e.startDate.ms, endMs: e.endDate.ms,
            title: e.title ?? "", place: e.location ?? "", note: e.notes ?? "",
            calendar: e.calendar.title, calendarID: e.calendar.calendarIdentifier, account: e.calendar.source.title,
            editable: e.calendar.allowsContentModifications,
            allDay: e.isAllDay, status: e.status.rawValue, availability: e.availability.rawValue,
            eventID: e.eventIdentifier ?? "", externalID: e.calendarItemExternalIdentifier, url: e.url?.absoluteString,
            timeZone: e.timeZone?.identifier, createdMs: e.creationDate?.ms, modifiedMs: e.lastModifiedDate?.ms,
            organizer: e.organizer.map(person), attendees: (e.attendees ?? []).map(person),
            rules: (e.recurrenceRules ?? []).map(rule),
            alarms: (e.alarms ?? []).map { EventFacts.Alarm(atMs: $0.absoluteDate?.ms, beforeS: -$0.relativeOffset) },
            placeLat: e.structuredLocation?.geoLocation?.coordinate.latitude,
            placeLon: e.structuredLocation?.geoLocation?.coordinate.longitude), in: tz)
    }

    static func person(_ p: EKParticipant) -> EventFacts.Person {
        EventFacts.Person(name: p.name, url: p.url.absoluteString, status: p.participantStatus.rawValue,
                          role: p.participantRole.rawValue, type: p.participantType.rawValue, isMe: p.isCurrentUser)
    }

    static func rule(_ r: EKRecurrenceRule) -> EventFacts.Rule {
        EventFacts.Rule(frequency: r.frequency.rawValue, interval: r.interval, firstWeekday: r.firstDayOfTheWeek,
                        weekdays: r.daysOfTheWeek?.map { EventFacts.Weekday(weekday: $0.dayOfTheWeek.rawValue, week: $0.weekNumber) },
                        monthDays: r.daysOfTheMonth?.map(\.intValue), months: r.monthsOfTheYear?.map(\.intValue),
                        yearWeeks: r.weeksOfTheYear?.map(\.intValue), yearDays: r.daysOfTheYear?.map(\.intValue),
                        positions: r.setPositions?.map(\.intValue), untilMs: r.recurrenceEnd?.endDate?.ms,
                        count: r.recurrenceEnd.flatMap { $0.endDate == nil ? $0.occurrenceCount : nil })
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
