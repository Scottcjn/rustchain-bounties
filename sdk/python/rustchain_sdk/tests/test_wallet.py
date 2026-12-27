"""
Tests for RustChainWallet.
"""

import json

import pytest
from click.testing import CliRunner

from rustchain_sdk.cli import main as cli_main
from rustchain_sdk.wallet import RustChainWallet


class TestRustChainWalletCreate:
    """Test wallet creation."""

    def test_create_wallet_128bit(self):
        """Create a 12-word (128-bit) wallet."""
        wallet = RustChainWallet.create(strength=128)
        assert wallet.address.startswith("RTC")
        assert len(wallet.address) == 3 + 40  # "RTC" + 40 hex chars
        assert len(wallet.seed_phrase) == 12

    def test_create_wallet_256bit(self):
        """Create a 24-word (256-bit) wallet."""
        wallet = RustChainWallet.create(strength=256)
        assert wallet.address.startswith("RTC")
        assert len(wallet.seed_phrase) == 24

    def test_create_wallet_invalid_strength(self):
        """Invalid strength raises ValueError."""
        with pytest.raises(ValueError, match="Strength must be 128"):
            RustChainWallet.create(strength=64)

    def test_wallet_address_is_deterministic_from_seed(self):
        """Same seed phrase always produces same address."""
        wallet1 = RustChainWallet.create(strength=128)
        wallet2 = RustChainWallet.from_seed_phrase(wallet1.seed_phrase)
        assert wallet1.address == wallet2.address

    def test_wallet_address_unique_per_wallet(self):
        """Two wallets have different addresses."""
        wallet1 = RustChainWallet.create(strength=128)
        wallet2 = RustChainWallet.create(strength=128)
        assert wallet1.address != wallet2.address


class TestRustChainWalletProperties:
    """Test wallet properties."""

    def test_address_property(self):
        """Address property returns correct address."""
        wallet = RustChainWallet.create(strength=128)
        assert wallet.address == wallet._address
        assert wallet.address.startswith("RTC")

    def test_public_key_hex_property(self):
        """Public key hex is a 64-char hex string."""
        wallet = RustChainWallet.create(strength=128)
        assert len(wallet.public_key_hex) == 64
        assert all(c in "0123456789abcdef" for c in wallet.public_key_hex)

    def test_seed_phrase_property(self):
        """Seed phrase is a list of words."""
        wallet = RustChainWallet.create(strength=128)
        assert isinstance(wallet.seed_phrase, list)
        assert len(wallet.seed_phrase) == 12
        assert all(isinstance(w, str) for w in wallet.seed_phrase)

    def test_private_key_hex_property(self):
        """Private key hex is a 64-char hex string."""
        wallet = RustChainWallet.create(strength=128)
        assert len(wallet.private_key_hex) == 64
        assert all(c in "0123456789abcdef" for c in wallet.private_key_hex)


class TestRustChainWalletSign:
    """Test signing operations."""

    def test_sign_returns_bytes(self):
        """Sign returns bytes of correct length."""
        wallet = RustChainWallet.create(strength=128)
        message = b"hello world"
        signature = wallet.sign(message)
        assert isinstance(signature, bytes)
        assert len(signature) == 64  # Ed25519 signature size

    def test_sign_is_deterministic(self):
        """Same message and key always produce same signature."""
        wallet = RustChainWallet.create(strength=128)
        message = b"hello world"
        sig1 = wallet.sign(message)
        sig2 = wallet.sign(message)
        assert sig1 == sig2

    def test_sign_different_messages_different_signatures(self):
        """Different messages produce different signatures."""
        wallet = RustChainWallet.create(strength=128)
        sig1 = wallet.sign(b"message one")
        sig2 = wallet.sign(b"message two")
        assert sig1 != sig2


class TestRustChainWalletTransfer:
    """Test transfer signing."""

    def test_sign_transfer_returns_dict(self):
        """sign_transfer returns a properly structured dict."""
        wallet = RustChainWallet.create(strength=128)
        transfer = wallet.sign_transfer("RTCrecipient123", 1000, fee=5)
        assert isinstance(transfer, dict)
        assert "from" in transfer
        assert "to" in transfer
        assert "amount" in transfer
        assert "fee" in transfer
        assert "timestamp" in transfer
        assert "signature" in transfer

    def test_sign_transfer_amount_and_fee(self):
        """Transfer contains correct amount and fee."""
        wallet = RustChainWallet.create(strength=128)
        transfer = wallet.sign_transfer("RTCrecipient123", 500, fee=10)
        assert transfer["amount"] == 500
        assert transfer["fee"] == 10
        assert transfer["to"] == "RTCrecipient123"

    def test_sign_transfer_timestamp_is_recent(self):
        """Transfer timestamp is a recent unix timestamp."""
        import time
        wallet = RustChainWallet.create(strength=128)
        before = int(time.time())
        transfer = wallet.sign_transfer("RTCrecipient123", 500, fee=0)
        after = int(time.time())
        assert before <= transfer["timestamp"] <= after


class TestRustChainWalletExportImport:
    """Test wallet export and import."""

    def test_export_returns_dict(self):
        """Export returns a JSON-serializable dict."""
        wallet = RustChainWallet.create(strength=128)
        data = wallet.export()
        assert isinstance(data, dict)
        assert "version" in data
        assert "address" in data
        assert "seed_phrase" in data
        assert data["version"] == 1

    def test_import_restores_wallet(self):
        """Importing exported data restores wallet."""
        original = RustChainWallet.create(strength=128)
        data = original.export()
        restored = RustChainWallet.import_(data)
        assert restored.address == original.address
        assert restored.seed_phrase == original.seed_phrase

    def test_import_unknown_version_raises(self):
        """Importing unknown version raises ValueError."""
        with pytest.raises(ValueError, match="Unknown export version"):
            RustChainWallet.import_({"version": 99, "seed_phrase": []})

    def test_from_seed_phrase_12_words(self):
        """12-word seed phrase creates valid wallet."""
        words = ["abandon"] * 12
        wallet = RustChainWallet.from_seed_phrase(words)
        assert wallet.address.startswith("RTC")
        assert len(wallet.seed_phrase) == 12

    def test_from_seed_phrase_invalid_length_raises(self):
        """Invalid word count raises ValueError."""
        with pytest.raises(ValueError, match="Seed phrase must be 12 or 24"):
            RustChainWallet.from_seed_phrase(["abandon"] * 10)

class TestRustChainWalletEdgeCases:
    """Additional wallet edge-case tests for import and signing helpers."""

    def test_from_seed_phrase_unknown_word_raises(self):
        """Unknown words are rejected instead of silently deriving a wrong wallet."""
        words = ["not-a-bip39-word"] * 12
        with pytest.raises(ValueError, match="Unknown seed word"):
            RustChainWallet.from_seed_phrase(words)

    def test_import_missing_seed_phrase_raises_key_error(self):
        """Import requires the exported seed_phrase field."""
        with pytest.raises(KeyError):
            RustChainWallet.import_({"version": 1})

    def test_sign_transfer_default_fee_is_zero(self):
        """Transfers omit fee argument default to zero."""
        wallet = RustChainWallet.create(strength=128)
        transfer = wallet.sign_transfer("RTCrecipient123", 42)
        assert transfer["fee"] == 0
        assert transfer["amount"] == 42
        assert len(transfer["signature"]) == 128

    def test_repr_contains_address_without_private_key_or_seed(self):
        """repr is safe: address only, no private key or seed words."""
        wallet = RustChainWallet.create(strength=128)
        rendered = repr(wallet)
        assert wallet.address in rendered
        assert wallet.private_key_hex not in rendered
        assert " ".join(wallet.seed_phrase) not in rendered


class TestSignTransferValidation:
    """Regression tests: sign_transfer must reject invalid amounts, fees, addresses."""

    @pytest.fixture
    def wallet(self):
        return RustChainWallet.create(strength=128)

    @pytest.mark.parametrize("amount", [0, -1, -1000])
    def test_non_positive_amount_raises(self, wallet, amount):
        """Zero or negative amounts must never be signed."""
        with pytest.raises(ValueError, match="amount must be a positive integer"):
            wallet.sign_transfer("RTCrecipient123", amount)

    @pytest.mark.parametrize("amount", [1.5, "100", None, True, False])
    def test_non_integer_amount_raises(self, wallet, amount):
        """Floats, strings, None and bools are not valid amounts."""
        with pytest.raises(ValueError, match="amount must be a positive integer"):
            wallet.sign_transfer("RTCrecipient123", amount)

    @pytest.mark.parametrize("fee", [-1, -100])
    def test_negative_fee_raises(self, wallet, fee):
        """Negative fees would mint value on settlement."""
        with pytest.raises(ValueError, match="fee must be a non-negative integer"):
            wallet.sign_transfer("RTCrecipient123", 100, fee=fee)

    @pytest.mark.parametrize("fee", [0.5, "0", None, True])
    def test_non_integer_fee_raises(self, wallet, fee):
        """Floats, strings, None and bools are not valid fees."""
        with pytest.raises(ValueError, match="fee must be a non-negative integer"):
            wallet.sign_transfer("RTCrecipient123", 100, fee=fee)

    @pytest.mark.parametrize(
        "address",
        ["", "RTCbob:100", "RTC bob", "RTCbob\n", "RTCböb", "RTCbob;DROP", None, 123],
    )
    def test_invalid_recipient_raises(self, wallet, address):
        """Empty, non-string, non-ASCII or delimiter-bearing recipients are rejected."""
        with pytest.raises(ValueError, match="to_address must be"):
            wallet.sign_transfer(address, 100)

    def test_colon_injection_cannot_shift_payload_fields(self, wallet):
        """A ':' in to_address previously shifted the colon-delimited fields:
        signing 5 units to 'RTCbob:100' produced bytes that parse positionally
        as 100 units to 'RTCbob' with fee 5, under a still-valid signature."""
        with pytest.raises(ValueError):
            wallet.sign_transfer("RTCbob:100", 5)
        # The legitimate transfer the injected payload impersonated still works.
        legit = wallet.sign_transfer("RTCbob", 100, fee=5)
        assert legit["to"] == "RTCbob"
        assert legit["amount"] == 100

    def test_valid_transfer_still_signed(self, wallet):
        """Happy path: positive int amount, zero or positive int fee, alphanumeric address."""
        transfer = wallet.sign_transfer("RTCrecipient123", 1, fee=0)
        assert transfer["amount"] == 1
        assert transfer["fee"] == 0
        payload = (
            f"{transfer['from']}:{transfer['to']}:{transfer['amount']}:"
            f"{transfer['fee']}:{transfer['timestamp']}"
        ).encode()
        assert wallet.verify(payload, bytes.fromhex(transfer["signature"]))

    def test_large_amount_accepted(self, wallet):
        """No arbitrary upper bound is imposed on amounts."""
        transfer = wallet.sign_transfer("RTCrecipient123", 2**63)
        assert transfer["amount"] == 2**63


class TestSeedPhraseWordValidation:
    """Regression tests: unknown seed words must be rejected, not silently accepted."""

    def test_single_typo_word_raises(self):
        """One mistyped word in an otherwise valid phrase raises ValueError."""
        words = RustChainWallet.create(strength=128).seed_phrase
        words[3] = "abandn"  # typo of a plausible wordlist entry
        with pytest.raises(ValueError, match="Unknown seed word"):
            RustChainWallet.from_seed_phrase(words)

    def test_unknown_word_reports_the_word(self):
        """The error names the offending word so the user can fix it."""
        words = ["abandon"] * 11 + ["definitelynotaword"]
        with pytest.raises(ValueError, match="definitelynotaword"):
            RustChainWallet.from_seed_phrase(words)

    def test_non_string_word_raises(self):
        """Non-string entries are rejected by wordlist membership."""
        with pytest.raises(ValueError, match="Unknown seed word"):
            RustChainWallet.from_seed_phrase(["abandon"] * 11 + [42])

    def test_valid_24_word_roundtrip(self):
        """A generated 24-word phrase passes validation and round-trips."""
        original = RustChainWallet.create(strength=256)
        restored = RustChainWallet.from_seed_phrase(original.seed_phrase)
        assert restored.address == original.address
        assert restored.private_key_hex == original.private_key_hex


class TestImportAddressBinding:
    """Regression tests: import_ must verify the seed phrase matches the exported address."""

    def test_import_mismatched_address_raises(self):
        """A seed phrase that derives a different address than exported is rejected."""
        wallet = RustChainWallet.create(strength=128)
        other = RustChainWallet.create(strength=128)
        data = wallet.export()
        data["seed_phrase"] = other.seed_phrase
        with pytest.raises(ValueError, match="does not match exported address"):
            RustChainWallet.import_(data)

    def test_import_tampered_address_field_raises(self):
        """A corrupted address field is detected against the derived address."""
        wallet = RustChainWallet.create(strength=128)
        data = wallet.export()
        data["address"] = "RTC" + "0" * 40
        with pytest.raises(ValueError, match="does not match exported address"):
            RustChainWallet.import_(data)

    def test_import_without_address_field_still_works(self):
        """Exports lacking an address field import via seed phrase alone."""
        wallet = RustChainWallet.create(strength=128)
        data = wallet.export()
        del data["address"]
        restored = RustChainWallet.import_(data)
        assert restored.address == wallet.address

    def test_import_valid_roundtrip_unchanged(self):
        """Happy path: untouched export imports to the same wallet."""
        wallet = RustChainWallet.create(strength=128)
        restored = RustChainWallet.import_(wallet.export())
        assert restored.address == wallet.address
        assert restored.private_key_hex == wallet.private_key_hex
class TestCliWalletSendValidation:
    """Regression tests: CLI reports validation errors cleanly instead of tracebacks."""

    @pytest.fixture
    def runner(self):
        return CliRunner()

    def test_send_typo_seed_word_exits_cleanly(self, runner):
        """An unknown seed word produces a clean error message and exit code 1."""
        seed = " ".join(["abandon"] * 11 + ["abandn"])
        result = runner.invoke(
            cli_main,
            ["wallet", "send", "RTCsender", "RTCrecipient123", "10", "--seed", seed],
        )
        assert result.exit_code == 1
        assert "Unknown seed word" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)

    def test_send_negative_amount_exits_cleanly(self, runner):
        """A negative amount is rejected before any network call."""
        wallet = RustChainWallet.from_seed_phrase(["abandon"] * 12)
        seed = " ".join(wallet.seed_phrase)
        result = runner.invoke(
            cli_main,
            ["wallet", "send", "--seed", seed, "--", wallet.address, "RTCrecipient123", "-5"],
        )
        assert result.exit_code == 1
        assert "amount must be a positive integer" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)


class TestCliWalletCreate:
    """Regression tests: `wallet create` must actually derive a wallet."""

    @pytest.fixture
    def runner(self):
        return CliRunner()

    def test_create_default_12_words_succeeds(self, runner):
        """Default `wallet create` exits 0 and renders a 12-word wallet."""
        result = runner.invoke(cli_main, ["wallet", "create"])
        assert result.exit_code == 0, result.output
        assert "Address:      RTC" in result.output
        assert "Seed Phrase (12 words):" in result.output
        assert "SAVE YOUR SEED PHRASE" in result.output

    def test_create_24_words_succeeds(self, runner):
        """`--words 24` exits 0 and renders a 24-word wallet."""
        result = runner.invoke(cli_main, ["wallet", "create", "--words", "24"])
        assert result.exit_code == 0, result.output
        assert "Seed Phrase (24 words):" in result.output

    def test_create_json_output_is_valid(self, runner):
        """`--json` emits a parseable v1 export with an RTC address."""
        result = runner.invoke(cli_main, ["wallet", "create", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["version"] == 1
        assert data["address"].startswith("RTC")
        assert len(data["address"]) == 3 + 40
        assert len(data["seed_phrase"]) == 12

    def test_create_invalid_word_count_errors_cleanly(self, runner):
        """Unsupported word count exits 1 with a clean message, no traceback."""
        result = runner.invoke(cli_main, ["wallet", "create", "--words", "10"])
        assert result.exit_code == 1
        assert "--words must be 12 or 24" in result.output
        assert "Traceback" not in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
