# Preloaded into the ZMediumToMarkdown CLI by bin/zmtm-local (RUBYOPT=-r...).
#
# Medium's Cloudflare layer hard-blocks non-browser clients on medium.com
# ("Sorry, you have been blocked"), and no cookie gets Net::HTTP past it.
# When a medium.com request is blocked, this reroutes it — and every later
# medium.com request in the same process — through `fetch()` inside a real
# Chrome page, which Cloudflare lets through.
#
# Env:
#   ZMTM_BROWSER_HEADLESS=0   show the Chrome window (default: headless)
#   BROWSER_PATH=<binary>     Chrome / Chrome for Testing binary to launch

gem 'ZMediumToMarkdown'
require 'Request'
require 'json'

# The gem's own recovery flow prompts on a TTY; fail fast and fall back here.
ENV['MEDIUM_NO_AUTO_BROWSER'] = '1'

module ZMTMBrowserRequest
    USER_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 ' \
                 '(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36'.freeze
    ORIGIN = 'https://medium.com'.freeze
    CHALLENGE_TITLE = /just a moment|attention required/i.freeze
    FETCH_JS = <<~JS.freeze
      fetch(arguments[0], {
        method: arguments[1],
        credentials: 'include',
        headers: arguments[2] === null ? {} : { 'Content-Type': 'application/json' },
        body: arguments[2] === null ? undefined : arguments[2]
      }).then(async r => ({ status: r.status, body: await r.text() }))
        .catch(e => ({ status: -1, body: String(e) }))
    JS

    # Quacks like the slice of Net::HTTPResponse the gem reads.
    class Response
        attr_reader :code, :body

        def initialize(code, body)
            @code = code.to_s
            @body = body
        end

        def read_body
            @body
        end

        def [](_name)
            nil
        end

        def get_fields(_name)
            nil
        end
    end

    @active = false
    @browser = nil

    class << self
        attr_accessor :active

        def mediumURL?(url)
            url.is_a?(String) && URI(url).host == 'medium.com'
        rescue URI::InvalidURIError
            false
        end

        def browser
            return @browser unless @browser.nil?

            require 'ferrum'
            headless = ENV['ZMTM_BROWSER_HEADLESS'].to_s != '0'
            $stderr.puts "→ Cloudflare blocked the direct request; using #{headless ? 'headless ' : ''}Chrome for medium.com"
            b = Ferrum::Browser.new(
                headless: headless,
                window_size: [1100, 800],
                timeout: 90,
                process_timeout: 30,
                browser_options: { 'user-agent' => USER_AGENT }
            )
            at_exit do
                begin
                    b.quit
                rescue StandardError
                    # best-effort shutdown
                end
            end
            ($cookies || {}).each do |name, value|
                next if value.nil? || value.to_s.empty?
                b.cookies.set(name: name, value: value.to_s, domain: '.medium.com', path: '/', secure: true)
            end
            b.go_to("#{ORIGIN}/")
            30.times do
                break unless b.title.to_s.match?(CHALLENGE_TITLE)
                sleep 1
            end
            @browser = b
        end

        def fetch(url, method, data)
            payload = data.nil? ? nil : JSON.dump(data)
            attempt = 0
            loop do
                attempt += 1
                result = browser.evaluate(FETCH_JS, url, method.upcase, payload)
                status = result['status'].to_i
                if status == 429 && attempt < 6
                    sleep attempt * 5
                    next
                end
                raise Request::CloudflareBlockedError.new(status, url) if status == 403
                raise "Error: in-browser fetch failed (#{result['body']}). URL: #{url}" if status == -1
                return Response.new(status, result['body'].to_s)
            end
        end
    end

    def URL(url, method = 'GET', data = nil, retryCount = 0)
        return super unless ZMTMBrowserRequest.mediumURL?(url)
        return ZMTMBrowserRequest.fetch(url, method, data) if ZMTMBrowserRequest.active

        begin
            super
        rescue Request::CloudflareBlockedError
            ZMTMBrowserRequest.active = true
            ZMTMBrowserRequest.fetch(url, method, data)
        end
    end
end

Request.singleton_class.prepend(ZMTMBrowserRequest)

# og:image lookups hit arbitrary third-party sites (mixtape / iframe link
# cards). When one of those sits behind its own Cloudflare bot wall (e.g.
# kkday.com), the gem mistakes the 403 for a Medium block and aborts the
# whole post. The image is optional: drop it and fall back to the plain
# link text instead.
module ZMTMSafeOGImage
    def fetchOGImage(url)
        super
    rescue Request::CloudflareBlockedError => e
        raise if ZMTMBrowserRequest.mediumURL?(url)
        $stderr.puts "⚠  og:image skipped (HTTP #{e.http_code}): #{url}"
        ""
    end
end

require 'Helper'
Helper.singleton_class.prepend(ZMTMSafeOGImage)
