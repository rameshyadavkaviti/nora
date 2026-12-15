from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_UP

from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder


class ExecutionError(RuntimeError):
    pass


def _amount(value: Decimal, *, rounding=ROUND_DOWN) -> str:
    return format(value.quantize(Decimal("0.0000001"), rounding=rounding), "f")


class StellarExecutor:
    def __init__(self, horizon_url: str, network: str, secret_key: str, quote_code: str, quote_issuer: str):
        self.server = Server(horizon_url=horizon_url)
        self.network_passphrase = Network.PUBLIC_NETWORK_PASSPHRASE if network == "public" else Network.TESTNET_NETWORK_PASSPHRASE
        self.keypair = Keypair.from_secret(secret_key)
        self.quote_asset = Asset(quote_code, quote_issuer)

    @property
    def public_key(self) -> str:
        return self.keypair.public_key

    def buy_xlm_strict_send(self, quote_amount: Decimal, minimum_xlm: Decimal) -> dict:
        try:
            account = self.server.load_account(self.public_key)
            tx = (
                TransactionBuilder(
                    source_account=account,
                    network_passphrase=self.network_passphrase,
                    base_fee=self.server.fetch_base_fee(),
                )
                .append_path_payment_strict_send_op(
                    destination=self.public_key,
                    send_asset=self.quote_asset,
                    send_amount=_amount(quote_amount, rounding=ROUND_DOWN),
                    dest_asset=Asset.native(),
                    dest_min=_amount(minimum_xlm, rounding=ROUND_UP),
                    path=[],
                )
                .set_timeout(30)
                .build()
            )
            tx.sign(self.keypair)
            return self.server.submit_transaction(tx)
        except Exception as exc:
            # Do not log request bodies, key material, or full exception payloads.
            raise ExecutionError(f"Stellar transaction failed: {type(exc).__name__}") from exc
