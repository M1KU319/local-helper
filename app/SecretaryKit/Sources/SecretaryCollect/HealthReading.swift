import Foundation
import SecretaryCore

/// 读健康库时的几处判断。不碰 HealthKit，在 Mac 上测；iPhone 上由 `HealthKitSource` 接上真的查询。
enum HealthReading {
    /// 读一页。库是整页转的，里面有一个样本转不了，整页都不给（`unreadable` 认出这种错）：就少读一半，再不行再少一半，
    /// 直到只读一个；还不行，坏的就是它，`skip` 记下它的编号，从它后面接着读。
    /// 别的错（锁屏、库读不了）和哪一个样本没关系，原样抛。
    static func page(limit: Int, unreadable: (any Error) -> Bool, read: (Int) async throws -> HealthPage,
                     skip: (any Error) async throws -> HealthPage, isolation: isolated (any Actor)? = #isolation) async throws -> HealthPage {
        var limit = limit
        while true {
            do {
                return try await read(limit)
            } catch let error where unreadable(error) {
                guard limit > 1 else { return try await skip(error) }
                limit /= 2
            }
        }
    }

    /// 样本一个一个转：转不了的单独记下，别的照样要。
    static func convert<T>(_ items: [T], type: String, uuid: (T) -> String,
                           _ convert: (T) throws -> HealthSample) -> (samples: [HealthSample], bad: [HealthPage.Bad]) {
        var samples: [HealthSample] = [], bad: [HealthPage.Bad] = []
        for item in items {
            do {
                samples.append(try convert(item))
            } catch {
                bad.append(HealthPage.Bad(uuid: uuid(item), type: type, reason: "里面有写不成 JSON 的值"))
            }
        }
        return (samples, bad)
    }

    /// 序列样本里面的点（路线、心跳、心电图）要再查一次。查不到（`fetch` 出错，或者没有这个样本）：先送没有点的，写明少了点。
    /// 锁屏、被取消不算查不到：抛出去，这一页下次再读。
    static func detailed(_ sample: HealthSample, isolation: isolated (any Actor)? = #isolation,
                         _ fetch: () async throws -> JSONValue?) async throws -> HealthSample {
        var s = sample
        do {
            if let fields = try await fetch() { s.fields = fields } else { s.detailsMissing = true }
        } catch let error as CollectError where error == .locked {
            throw error
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            s.detailsMissing = true
        }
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
}
