import Foundation

/// 时间的说法。界面全是中文，日期也固定用中文写。
enum Fmt {
    static let locale = Locale(identifier: "zh_CN")

    static func date(_ ms: Int) -> Date {
        Date(timeIntervalSince1970: Double(ms) / 1000)
    }

    /// 列表里的时间：今天只写几点，昨天写“昨天”，今年写月日，更早写年月日。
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

    /// “30 分钟前”“2 天后”；一分钟以内：过去的说“刚才”，将来的说“马上”。
    static func relative(_ ms: Int, now: Date = .now) -> String {
        let d = date(ms).timeIntervalSince(now)
        if abs(d) < 60 { return d > 0 ? "马上" : "刚才" }
        let f = RelativeDateTimeFormatter()
        f.locale = locale
        f.unitsStyle = .full
        return f.localizedString(for: date(ms), relativeTo: now)
    }
}
