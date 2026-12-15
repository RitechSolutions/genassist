import Foundation

/// The SDK's only way to write to the device log.
///
/// Every call compiles away in release builds (`DEBUG` is not defined there), so an app
/// shipped with this SDK writes nothing to the device log through it. In debug builds,
/// messages are printed, but they must never carry message text, payloads or the API key:
/// log counts, sizes and states instead, and pass any URL or error through `redact(_:)`.
enum GenassistLog {
    /// Prints `message` in debug builds only. The message is not even built in release builds.
    static func debug(_ message: @autoclosure () -> String) {
        #if DEBUG
        print("[GenassistChat] \(message())")
        #endif
    }

    /// Query parameters whose values are secrets.
    private static let secretParameterPattern =
        "(?i)\\b(api_key|apikey|api-key|access_token|token)=[^&#\\s\"',;)]*"

    /// Returns `text` with the value of every secret query parameter (such as `api_key`)
    /// replaced by `***`. Use it on URLs and on error descriptions, since a URL error
    /// carries the URL that failed.
    static func redact(_ text: String) -> String {
        text.replacingOccurrences(
            of: secretParameterPattern,
            with: "$1=***",
            options: .regularExpression
        )
    }

    /// An error's description with any secret query parameter masked.
    static func redact(_ error: Error) -> String {
        redact(String(describing: error))
    }
}
