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
    /// 只用来跳过 HealthKitReporter 读不懂的那一个样本。
    let store = HKHealthStore()
    let byID: [String: any SampleType]
    /// 正在盯着变化的那个查询。只在主线程上用。
    var observing: QueryHandle?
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

    public var available: Bool { HKHealthStore.isHealthDataAvailable() }

    public func asked(_ types: [String]) async throws -> Bool {
        try await withCheckedThrowingContinuation { c in
            // 记着问过、这个系统版本已经没有的类型不管。
            reporter.manager.authorizationRequestStatus(toRead: types.compactMap { byID[$0] }, toWrite: []) { status, error in
                switch status {
                case .unnecessary: c.resume(returning: true)
                case .shouldRequest: c.resume(returning: false)
                default: c.resume(throwing: error.map(Self.mapped) ?? CollectError.healthAuthUnknown)
                }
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

    /// 样本一个一个转（`HealthReading`）：转不了的进 `bad`，不挡着同一种的别的。
    public func read(_ type: String, after anchor: Data?, limit: Int) async throws -> HealthPage {
        var page = try await HealthReading.page(limit: Self.series.contains(type) ? min(limit, Self.seriesPage) : limit, unreadable: {
            if case HealthKitError.parsingFailed = $0 { true } else { false }
        }, read: { try await query(type, after: anchor, limit: $0) }, skip: { try await skipOne(type, after: anchor, $0) })
        if Self.series.contains(type) {
            for (i, s) in page.samples.enumerated() {
                page.samples[i] = try await HealthReading.detailed(s) { try await details(s) }
                if type == Self.electrocardiogram { page.samples[i].fields = HealthReading.compactVoltages(page.samples[i].fields) }
            }
        }
        return page
    }

    private func query(_ type: String, after anchor: Data?, limit: Int) async throws -> HealthPage {
        try await withCheckedThrowingContinuation { c in
            do {
                let query = try reporter.reader.anchoredObjectQuery(type: byID[type]!, anchor: anchor.map(Anchor.init(data:)),
                                                                     limit: limit) { _, samples, deleted, anchor, error in
                    if let error { return c.resume(throwing: Self.mapped(error)) }
                    let read = HealthReading.convert(samples, type: type, uuid: \.uuid) { try Self.sample($0, type: type) }
                    c.resume(returning: HealthPage(samples: read.samples, deleted: deleted.map(\.uuid), anchor: anchor!.data,
                                                   done: samples.count + deleted.count < limit, bad: read.bad))
                }
                reporter.manager.executeQuery(query)
            } catch {
                c.resume(throwing: error)
            }
        }
    }

    /// 紧接着书签的这一个样本 HealthKitReporter 转不了（`error` 里写着它的编号），也不给下一个书签：直接问 HealthKit 要这一个，
    /// 只取编号和它后面的书签。问到的不是出错的那一个（刚好被删了）：照原来的错抛，下次再读。
    private func skipOne(_ type: String, after anchor: Data?, _ error: any Error) async throws -> HealthPage {
        let from = try anchor.map { try NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: $0)! }
        return try await withCheckedThrowingContinuation { c in
            store.execute(HKAnchoredObjectQuery(type: sampleType(type), predicate: nil, anchor: from, limit: 1) {
                _, samples, deleted, next, failure in
                if let failure { return c.resume(throwing: Self.mapped(failure)) }
                guard let uuid = samples?.first?.uuid.uuidString, error.localizedDescription.contains(uuid) else {
                    return c.resume(throwing: error)
                }
                do {
                    c.resume(returning: HealthPage(
                        samples: [], deleted: (deleted ?? []).map(\.uuid.uuidString),
                        anchor: try NSKeyedArchiver.archivedData(withRootObject: next!, requiringSecureCoding: true), done: false,
                        bad: [HealthPage.Bad(uuid: uuid, type: type, reason: "HealthKitReporter 读不懂它")]))
                } catch {
                    c.resume(throwing: error)
                }
            })
        }
    }

    private func sampleType(_ type: String) -> HKSampleType {
        switch byID[type]! {
        case is QuantityType: HKQuantityType(HKQuantityTypeIdentifier(rawValue: type))
        case is CategoryType: HKCategoryType(HKCategoryTypeIdentifier(rawValue: type))
        case is WorkoutType: HKObjectType.workoutType()
        case let series as SeriesType: series == .heartbeatSeries ? HKSeriesType.heartbeat() : HKSeriesType.workoutRoute()
        case is ElectrocardiogramType: HKObjectType.electrocardiogramType()
        case is AudiogramType: HKObjectType.audiogramSampleType()
        case is StateOfMindType: HKObjectType.stateOfMindType()
        default: HKScoredAssessmentType(HKScoredAssessmentTypeIdentifier(rawValue: type))
        }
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

    /// 序列样本，带里面的点。健康库里没有这个样本（刚被删掉，删除下次读到）是 nil。
    func details(_ s: HealthSample) async throws -> JSONValue? {
        let predicate = HKQuery.predicateForObject(with: UUID(uuidString: s.uuid)!)
        return try await withCheckedThrowingContinuation { c in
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
    }

    // MARK: - 后台叫醒

    /// 健康库有变化时系统在后台叫醒 App（要 entitlement `com.apple.developer.healthkit.background-delivery`）。
    /// `changed` 做完要调 `done`，不调系统会越来越少叫。再调一次就是重新登记：先停掉上一次的。
    @MainActor
    public func observe(_ changed: @escaping @Sendable (_ done: @escaping @Sendable () -> Void) -> Void) throws {
        for t in readTypes {
            reporter.observer.enableBackgroundDelivery(type: t, frequency: .immediate) { _, error in
                if let error { print("登记不了 \(t.identifier ?? "") 的后台叫醒：\(error.localizedDescription)") }
            }
        }
        if let observing { reporter.manager.stopQuery(observing) }
        let query = try reporter.observer.observerQuery(descriptors: types.map { QueryDescriptor(type: byID[$0]!) }) {
            _, _, _, completion in
            nonisolated(unsafe) let completion = completion
            changed { completion() }
        }
        reporter.manager.executeQuery(query)
        observing = query
    }
}
#endif
