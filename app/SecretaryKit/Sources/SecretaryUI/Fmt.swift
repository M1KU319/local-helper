import Foundation
import SecretaryCore

/// 时间的说法。界面全是中文，日期也固定用中文写。
enum Fmt {
    static let locale = Locale(identifier: "zh_CN")

    static func date(_ ms: Int) -> Date {
        Date(timeIntervalSince1970: Double(ms) / 1000)
    }

    /// 对话列表、消息上的时间：今天只写几点，昨天写“昨天”，今年写月日，更早写年月日。
    static func short(_ ms: Int, now: Date = .now) -> String {
        let d = date(ms)
        let cal = Calendar.current
        let time = d.formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits).locale(locale))
        if cal.isDate(d, inSameDayAs: now) { return time }
        if let y = cal.date(byAdding: .day, value: -1, to: now), cal.isDate(d, inSameDayAs: y) { return "昨天 \(time)" }
        if cal.isDate(d, equalTo: now, toGranularity: .year) {
            return d.formatted(.dateTime.month().day().locale(locale))
        }
        return d.formatted(.dateTime.year().month().day().locale(locale))
    }

    /// 提醒的时间：“12月11日 周五 20:00”，今天、明天、昨天直接说。
    static func due(_ ms: Int, now: Date = .now) -> String {
        let d = date(ms)
        let cal = Calendar.current
        let time = d.formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits).locale(locale))
        for (offset, word) in [(0, "今天"), (1, "明天"), (-1, "昨天")] {
            if let day = cal.date(byAdding: .day, value: offset, to: now), cal.isDate(d, inSameDayAs: day) {
                return "\(word) \(time)"
            }
        }
        return d.formatted(.dateTime.month().day().weekday(.abbreviated).locale(locale)) + " " + time
    }

    /// 这条提醒的时间。时间都照这台设备的时区写；它自己的时区名系统认不出时，旁边写上那个名字。
    static func due(_ r: Reminder, now: Date = .now) -> String {
        due(r.dueMs, now: now) + (TimeZone(identifier: r.tz) == nil ? "（原来的时区：\(r.tz)）" : "")
    }

    /// 重复提醒的规则，“每天 08:00”。钟点是它自己那个时区的：和这台设备的不一样时写明是哪儿的（“英国时间每天 08:00”），
    /// 不然和旁边照这台设备写的“下一次”对不上。
    static func rule(_ r: Reminder) -> String {
        let due = date(r.dueMs)
        guard let zone = TimeZone(identifier: r.tz), zone.secondsFromGMT(for: due) != TimeZone.current.secondsFromGMT(for: due)
        else { return r.repeats!.text }
        return zone.localizedName(for: .shortGeneric, locale: locale)! + r.repeats!.text
    }

    /// “30 分钟前”“2 天后”；一分钟以内：过去的说“刚才”，将来的说“马上”。
    static func relative(_ ms: Int, now: Date = .now) -> String {
        let d = date(ms).timeIntervalSince(now)
        if abs(d) < 60 { return d > 0 ? "马上" : "刚才" }
        let f = RelativeDateTimeFormatter()
        f.locale = locale
        f.unitsStyle = .full
        return f.localizedString(for: date(ms), relativeTo: now)
    }

    /// 后台给的 ISO 8601 时间（freshness 里的），写成“12月9日 14:05”。认不出就原样给。
    static func iso(_ s: String) -> String {
        let plain = Date.ISO8601FormatStyle()
        let fractional = Date.ISO8601FormatStyle(includingFractionalSeconds: true)
        guard let d = (try? plain.parse(s)) ?? (try? fractional.parse(s)) else { return s }
        return d.formatted(.dateTime.month().day().hour(.twoDigits(amPM: .omitted)).minute(.twoDigits).locale(locale))
    }

    /// 毫秒写成“22.7 秒”。
    static func seconds(_ ms: Int) -> String {
        String(format: "%.1f 秒", Double(ms) / 1000)
    }
}
