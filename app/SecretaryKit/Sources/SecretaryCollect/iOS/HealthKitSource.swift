#if os(iOS)
import Foundation
import HealthKit
import HealthKitReporter
import SecretaryCore

/// 健康数据。HealthKitReporter 读：它有全部类型的表、每种的单位，把样本转成 Codable；书签是 HealthKit 的 anchor。
///
/// 读这些：数量（步数、心率……）、分类（睡眠、症状……）、锻炼、锻炼路线、心跳序列、心电图、听力图、心情、问卷。
/// 不读：要专门权限的临床记录、要一份份授权的视力处方和用药、CDA 文档；血压、食物这类“相关”不单独读，组成它们的样本已经读了。
public final class HealthKitSource: HealthSource, @unchecked Sendable {
    let reporter = HealthKitReporter()
    let byID: [String: any SampleType]
    public let types: [String]

    /// 这几种要再查一次才拿得到里面的点（路线的定位点、每一下心跳、心电图的电压）。
    static let heartbeat = "HKDataTypeIdentifierHeartbeatSeries"
    static let electrocardiogram = "HKDataTypeIdentifierElectrocardiogram"
    static let series: Set<String> = [Mapping.route, heartbeat, electrocardiogram]
    /// 这几种一页少读些：每个样本还要单独查一次。
    static let seriesPage = 20

    public init() {
        func all<T: SampleType & CaseIterable>(_ t: T.Type) -> [any SampleType] { t.allCases.map { $0 } }
        let list = all(QuantityType.self) + all(CategoryType.self) + all(WorkoutType.self) + all(SeriesType.self)
            + all(ElectrocardiogramType.self) + all(AudiogramType.self) + all(StateOfMindType.self) + all(ScoredAssessmentType.self)
        var byID: [String: any SampleType] = [:]
        for t in list {
            if let id = t.identifier { byID[id] = t }   // 这个系统版本没有的类型没有编号
        }
        self.byID = byID
        types = list.compactMap(\.identifier)
    }

    var readTypes: [any ObjectType] { types.map { byID[$0]! } }

    /// iOS 不告诉 App 读权限是允许还是拒绝：只知道问过没有。
    public func authorization() async -> CollectAuth {
        guard HKHealthStore.isHealthDataAvailable() else { return .unavailable }
        return await withCheckedContinuation { c in
            reporter.manager.authorizationRequestStatus(toRead: readTypes, toWrite: []) { status, _ in
                c.resume(returning: status == .unnecessary ? .asked : .notAsked)
            }
        }
    }

    public func requestAuthorization() async throws {
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, any Error>) in
            reporter.manager.requestAuthorization(toRead: readTypes, toWrite: []) { _, error in
                if let error { c.resume(throwing: error) } else { c.resume() }
            }
        }
    }

    public func read(_ type: String, after anchor: Data?, limit: Int) async throws -> HealthPage {
        let limit = Self.series.contains(type) ? min(limit, Self.seriesPage) : limit
        let (samples, deleted, next): ([HealthSample], [String], Data) = try await withCheckedThrowingContinuation { c in
            do {
                let query = try reporter.reader.anchoredObjectQuery(type: byID[type]!, anchor: anchor.map(Anchor.init(data:)),
                                                                     limit: limit) { _, samples, deleted, anchor, error in
                    if let error { return c.resume(throwing: Self.mapped(error)) }
                    do {
                        c.resume(returning: (try samples.map { try Self.sample($0, type: type) }, deleted.map(\.uuid), anchor!.data))
                    } catch {
                        c.resume(throwing: error)
                    }
                }
                reporter.manager.executeQuery(query)
            } catch {
                c.resume(throwing: error)
            }
        }
        var full = samples
        if Self.series.contains(type) {
            full = []
            for s in samples { full.append(try await details(s)) }
        }
        return HealthPage(samples: full, deleted: deleted, anchor: next, done: samples.count + deleted.count < limit)
    }

    static func sample(_ s: any Sample, type: String) throws -> HealthSample {
        HealthSample(uuid: s.uuid, type: type, startMs: Int((s.startTimestamp * 1000).rounded()),
                     endMs: Int((s.endTimestamp * 1000).rounded()), fields: try JSONValue(encoding: s))
    }

    /// 锁屏时 HealthKit 读不了。
    static func mapped(_ error: any Error) -> any Error {
        if let e = error as? HKError, e.code == .errorDatabaseInaccessible { return CollectError.locked }
        return error
    }

    /// 序列样本里面的点。样本刚被删掉查不到：原样留着，删除下次读到。
    func details(_ s: HealthSample) async throws -> HealthSample {
        let predicate = HKQuery.predicateForObject(with: UUID(uuidString: s.uuid)!)
        let fields: JSONValue? = try await withCheckedThrowingContinuation { c in
            func done(_ value: (some Encodable)?, _ error: (any Error)?) {
                if let error { return c.resume(throwing: Self.mapped(error)) }
                do { c.resume(returning: try value.map { try JSONValue(encoding: $0) }) } catch { c.resume(throwing: error) }
            }
            do {
                let query: QueryHandle
                switch s.type {
                case Mapping.route:
                    query = try reporter.reader.workoutRouteQuery(predicate: predicate) { routes, error in done(routes.first, error) }
                case Self.heartbeat:
                    query = try reporter.reader.heartbeatSeriesQuery(predicate: predicate) { series, error in done(series.first, error) }
                default:
                    query = try reporter.reader.electrocardiogramQuery(predicate: predicate, withVoltageMeasurements: true) { ecgs, error in
                        done(ecgs.first, error)
                    }
                }
                reporter.manager.executeQuery(query)
            } catch {
                c.resume(throwing: error)
            }
        }
        guard let fields else { return s }
        var s = s
        s.fields = s.type == Self.electrocardiogram ? Self.compactVoltages(fields) : fields
        return s
    }

    /// 心电图的电压每秒 512 个：只留数值一串（单位另记），不然一条超过 512 KB。
    static func compactVoltages(_ fields: JSONValue) -> JSONValue {
        guard case .object(var f) = fields, case .object(var h)? = f["harmonized"],
              case .array(let measurements)? = h.removeValue(forKey: "voltageMeasurements") else {
            preconditionFailure("HealthKitReporter 的心电图没有 voltageMeasurements")
        }
        h["voltages"] = .array(measurements.map { $0["harmonized"]?["value"] ?? .null })
        h["voltage_unit"] = measurements.first?["harmonized"]?["unit"] ?? .null
        f["harmonized"] = .object(h)
        return .object(f)
    }

    // MARK: - 后台叫醒

    /// 健康库有变化时系统在后台叫醒 App（要 entitlement `com.apple.developer.healthkit.background-delivery`）。
    /// `changed` 做完要调 `done`，不调系统会越来越少叫。
    public func observe(_ changed: @escaping @Sendable (_ done: @escaping @Sendable () -> Void) -> Void) throws {
        for t in readTypes {
            reporter.observer.enableBackgroundDelivery(type: t, frequency: .immediate) { _, _ in }
        }
        let query = try reporter.observer.observerQuery(descriptors: types.map { QueryDescriptor(type: byID[$0]!) }) {
            _, _, _, completion in
            nonisolated(unsafe) let completion = completion
            changed { completion() }
        }
        reporter.manager.executeQuery(query)
    }
}
#endif
