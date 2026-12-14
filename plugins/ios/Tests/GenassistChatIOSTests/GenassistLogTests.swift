import Foundation
import Testing
@testable import GenassistChatIOS

@Suite struct GenassistLogRedactTests {
    @Test func masksApiKeyInWebSocketURL() {
        let url = "wss://api.example.com/api/conversations/ws/abc?api_key=sk-secret-123&lang=en&topics=message"
        let redacted = GenassistLog.redact(url)
        #expect(!redacted.contains("sk-secret-123"))
        #expect(redacted == "wss://api.example.com/api/conversations/ws/abc?api_key=***&lang=en&topics=message")
    }

    @Test func masksApiKeyWhenItIsTheLastParameter() {
        let redacted = GenassistLog.redact("wss://h/ws/1?lang=en&api_key=sk-secret-123")
        #expect(redacted == "wss://h/ws/1?lang=en&api_key=***")
    }

    @Test func masksRegardlessOfCase() {
        let redacted = GenassistLog.redact("wss://h/ws/1?API_KEY=sk-secret-123&lang=en")
        #expect(!redacted.contains("sk-secret-123"))
    }

    @Test func masksOtherSecretParameters() {
        let redacted = GenassistLog.redact("https://h/x?token=t1&access_token=t2&apikey=t3&api-key=t4")
        #expect(redacted == "https://h/x?token=***&access_token=***&apikey=***&api-key=***")
    }

    @Test func masksApiKeyInsideAnErrorDescription() {
        let failingURL = URL(string: "wss://h/ws/1?api_key=sk-secret-123&lang=en")!
        let error = URLError(.cannotConnectToHost, userInfo: [
            NSURLErrorFailingURLErrorKey: failingURL,
            NSURLErrorFailingURLStringErrorKey: failingURL.absoluteString,
        ])
        #expect(String(describing: error).contains("sk-secret-123"))
        #expect(!GenassistLog.redact(error).contains("sk-secret-123"))
    }

    @Test func leavesTextWithoutSecretsUnchanged() {
        let url = "wss://h/api/conversations/ws/abc?lang=en&topics=message&X-Tenant-Id=acme"
        #expect(GenassistLog.redact(url) == url)
    }
}
