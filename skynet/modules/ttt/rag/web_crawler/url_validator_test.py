import pytest

from skynet.modules.ttt.rag.web_crawler.url_validator import is_private_ip, URLValidationError, validate_url


class TestIsPrivateIp:
    @pytest.mark.parametrize(
        'ip',
        [
            # plain IPv4 internal ranges
            '10.0.0.1',
            '172.16.0.1',
            '192.168.1.1',
            '127.0.0.1',
            '127.0.0.2',
            '169.254.169.254',
            '169.254.170.23',
            # ranges missing from the original blocklist
            '0.0.0.0',
            '0.1.2.3',
            '100.64.0.1',
            '100.127.255.254',
            '198.18.0.1',
            '240.0.0.1',
            '255.255.255.255',
            '224.0.0.1',
            # IPv6 internal ranges
            '::1',
            '::',
            'fc00::1',
            'fe80::1',
            'ff02::1',
            # IPv4-mapped IPv6 wrapping internal IPv4 addresses
            '::ffff:169.254.169.254',
            '::ffff:127.0.0.1',
            '::ffff:127.0.0.2',
            '::ffff:10.0.0.1',
            '::ffff:192.168.1.1',
            '::ffff:100.64.0.1',
            '::ffff:0.0.0.0',
            # NAT64, 6to4 and IPv4-compatible forms wrapping internal IPv4 addresses
            '64:ff9b::a9fe:a9fe',
            '64:ff9b::7f00:1',
            '2002:a9fe:a9fe::1',
            '2002:0a00:0001::1',
            '::a9fe:a9fe',
        ],
    )
    def test_blocks_internal_addresses(self, ip):
        assert is_private_ip(ip) is True

    @pytest.mark.parametrize(
        'ip',
        [
            '8.8.8.8',
            '1.1.1.1',
            '2606:4700:4700::1111',
            '::ffff:8.8.8.8',
            '64:ff9b::808:808',
        ],
    )
    def test_allows_public_addresses(self, ip):
        assert is_private_ip(ip) is False

    def test_non_ip_is_not_flagged(self):
        assert is_private_ip('example.com') is False


class TestValidateUrl:
    @pytest.mark.parametrize(
        'url',
        [
            'https://[::ffff:169.254.169.254]/latest/meta-data/',
            'https://[::ffff:127.0.0.2]:6443/',
            'https://[::ffff:a9fe:a9fe]/',
            'https://[64:ff9b::a9fe:a9fe]/',
            'https://100.64.0.1/',
            'https://0.0.0.0/',
            'https://0/',
            'https://2852039166/',
        ],
    )
    def test_rejects_internal_hosts(self, url):
        with pytest.raises(URLValidationError):
            validate_url(url)

    def test_rejects_non_https(self):
        with pytest.raises(URLValidationError):
            validate_url('http://8.8.8.8/')

    def test_accepts_public_ip_host(self):
        validate_url('https://8.8.8.8/')
