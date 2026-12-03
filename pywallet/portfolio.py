"""Portofolio: gabungan saldo on-chain + harga, diurutkan, dan total dalam USD / IDR / ETH.

File ini 'merangkai' rpc.py (saldo), prices.py (harga), tokens.py (daftar token), dan history.py. Hasilnya satu
objek Snapshot yang langsung dipakai layar lobi.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable, Sequence

from .history import HistoryService
from .formatting import UNIT_ETH, UNIT_IDR, UNIT_USD
from .httpclient import HttpClient, UrllibClient
from .networks import MODE_MAINNET, NETWORKS
from .prices import PriceService, Quote
from .rpc import RpcClient, RpcError, fetch_balances, fetch_token_info
from .tokens import Token, active_networks, tokens_for_mode

ETH_PRICE_SYMBOL = "ETHUSDT"


@dataclass(frozen=True)
class AssetRow:
    """Satu baris aset di lobi: token, jumlah yang dimiliki, dan harganya."""
    token: Token
    amount: Decimal | None          # None = gagal dimuat
    price_usd: float | None
    change_pct: float | None

    @property
    def has_balance(self) -> bool:
        """True bila jumlah koin lebih dari 0."""
        return self.amount is not None and self.amount > 0

    @property
    def value_usd(self) -> float | None:
        """Nilai aset dalam USD = jumlah x harga satuan; None bila salah satunya tidak diketahui."""
        if self.amount is None or self.price_usd is None:
            return None
        return float(self.amount) * self.price_usd

    @property
    def rank_value(self) -> float:
        """Nilai pembanding untuk pengurutan (di testnet memakai harga referensi mainnet)."""
        return self.value_usd or 0.0


def sort_assets(rows: list[AssetRow]) -> list[AssetRow]:
    """Aset yang dimiliki dulu (nilai terbesar -> terkecil); saldo 0 menyusul, urut abjad."""

    def key(r: AssetRow):
        symbol = r.token.symbol.lower()
        if r.has_balance:
            return (0, -r.rank_value, -float(r.amount), symbol, r.token.network)
        return (1, 0.0, 0.0, symbol, r.token.network)

    return sorted(rows, key=key)


@dataclass
class Snapshot:
    """Potret keadaan dompet pada satu waktu: semua baris aset, kurs, dan galat. Berisi rumus total/konversi."""
    mode: str
    address: str
    rows: list[AssetRow]
    usd_idr: float | None = None
    eth_usd: float | None = None
    eth_change: float | None = None
    eth_spark: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)   # rincian teknis galat (untuk tooltip)
    resolved_ids: dict[tuple[str, str], str] = field(default_factory=dict)   # (jaringan, alamat) -> ID koin CoinGecko baru
    price_updates: dict[str, tuple[float, float | None, float]] = field(default_factory=dict)   # harga baru untuk disimpan
    fetched_at: float = field(default_factory=time.time)

    @property
    def fiat_enabled(self) -> bool:
        """Nilai USD/IDR selalu ditampilkan. Di testnet itu hanya perkiraan dari harga mainnet (lihat `is_reference`)."""
        return True

    @property
    def is_reference(self) -> bool:
        """True bila nilainya perkiraan dari harga mainnet (aset testnet sebenarnya tidak bernilai uang)."""
        return self.mode != MODE_MAINNET

    @property
    def has_holdings(self) -> bool:
        """True bila ada aset yang saldonya lebih dari 0."""
        return any(r.has_balance for r in self.rows)

    def total_usd(self) -> float:
        """Total semua aset dalam USD (aset tanpa harga dihitung 0)."""
        return sum(r.value_usd or 0.0 for r in self.rows)

    def has_unpriced_holdings(self) -> bool:
        """True bila ada aset bersaldo yang harganya tidak diketahui (total sebenarnya lebih besar)."""
        return self.fiat_enabled and any(r.has_balance and r.price_usd is None for r in self.rows)

    def change_pct(self) -> float | None:
        """Perubahan 24 jam portofolio, ditimbang dengan nilai tiap aset."""
        # Harga 24 jam lalu = nilai sekarang / (1 + persen/100). Jumlahkan 'sekarang' dan 'dulu' semua aset,
        # lalu hitung persen perubahannya; aset bernilai besar otomatis lebih berpengaruh.
        now = prev = 0.0
        for r in self.rows:
            v = r.value_usd
            if not v or r.change_pct is None:
                continue
            now += v
            prev += v / (1 + r.change_pct / 100)
        return (now / prev - 1) * 100 if prev > 0 else None

    def total_eth(self) -> Decimal | None:
        """Total aset dinyatakan dalam ETH = total USD / harga 1 ETH (Decimal agar tidak ada galat pembulatan)."""
        if not self.eth_usd:
            return None
        return Decimal(str(self.total_usd())) / Decimal(str(self.eth_usd))

    def total_in(self, unit: str):
        """Total dalam satuan yang dipilih; None bila data pendukung (kurs/harga) belum ada."""
        if unit == UNIT_USD:
            return self.total_usd()
        if unit == UNIT_IDR:
            return self.total_usd() * self.usd_idr if self.usd_idr else None
        if unit == UNIT_ETH:
            return self.total_eth()
        raise ValueError(unit)

    def row_value(self, row: AssetRow, unit: str):
        """Nilai satu aset dalam satuan terpilih; None jika tidak tersedia / testnet."""
        usd = row.value_usd
        if usd is None:
            return None
        if unit == UNIT_USD:
            return usd
        if unit == UNIT_IDR:
            return usd * self.usd_idr if self.usd_idr else None
        if unit == UNIT_ETH:
            return Decimal(str(usd)) / Decimal(str(self.eth_usd)) if self.eth_usd else None
        raise ValueError(unit)


class PortfolioService:
    """Pengumpul data portofolio: membuat klien RPC tiap jaringan, layanan harga, dan layanan riwayat."""
    def __init__(self, http: HttpClient | None = None):
        self.http = http or UrllibClient()
        self.prices = PriceService(self.http)
        self._rpc = {k: RpcClient(self.http, n.rpc_urls) for k, n in NETWORKS.items()}
        self.history = HistoryService(self.http, self.rpc_for)

    def rpc_for(self, network: str) -> RpcClient:
        """Klien RPC untuk jaringan tertentu (dipakai juga oleh tx.py dan swap.py)."""
        return self._rpc[network]

    def token_info(self, network: str, address: str):
        """Baca nama/simbol/desimal token dari blockchain (untuk fitur tambah token)."""
        return fetch_token_info(self._rpc[network], address)

    # === FITUR: Total aset (saldo x harga, USD / IDR / ETH) ===
    # Langkah: (1) tentukan token yang tampil (bawaan + kustom - yang disembunyikan); (2) ambil saldo tiap jaringan
    # dan harga/kurs SECARA PARALEL (thread) agar cepat; (3) saldo mentah dibagi 10**desimal (mis. wei -> ETH);
    # (4) cocokkan harga (Binance, lalu CoinGecko, lalu harga cadangan stablecoin); (5) bungkus jadi Snapshot.
    # Kegagalan satu sumber hanya menambah catatan galat, tidak menghentikan seluruh pemuatan.
    def load(self, address: str, mode: str, custom_tokens: Sequence[Token] = (),
             hidden: Iterable[tuple[str, str]] = (),
             price_cache: dict[str, tuple[float, float | None, float]] | None = None) -> Snapshot:
        """Muat saldo dan harga semua token untuk satu alamat pada satu mode (Mainnet/Testnet)."""
        tokens = tokens_for_mode(mode, custom_tokens, hidden)
        networks = active_networks(mode, custom_tokens, hidden)
        symbols = {t.price_symbol for t in tokens if t.price_symbol} | {ETH_PRICE_SYMBOL}

        with ThreadPoolExecutor(max_workers=2 * len(networks) + 3) as pool:
            bal_futures = {
                net.key: pool.submit(
                    fetch_balances, self._rpc[net.key], address, [t for t in tokens if t.network == net.key]
                )
                for net in networks
            }
            quotes_f = pool.submit(self.prices.quotes, symbols)
            custom_f = {
                net.key: pool.submit(
                    self.prices.custom_quotes, net.coingecko_platform,
                    [(t.address, t.coingecko_id) for t in tokens if t.custom and t.network == net.key and t.address],
                    price_cache,
                )
                for net in networks if net.coingecko_platform
            }
            idr_f = pool.submit(self.prices.usd_idr)
            spark_f = pool.submit(self.prices.sparkline, ETH_PRICE_SYMBOL)

            balances: dict[str, int | RpcError] = {}
            for fut in bal_futures.values():
                balances.update(fut.result())
            quotes: dict[str, Quote] = quotes_f.result()
            custom_prices = {net: f.result() for net, f in custom_f.items()}
            usd_idr = idr_f.result()
            spark = spark_f.result()

        errors: list[str] = []
        failed_networks = {NETWORKS[t.network].name for t in tokens if isinstance(balances.get(t.key), RpcError)}
        errors.extend(f"Saldo {name} gagal dimuat" for name in sorted(failed_networks))
        details: list[str] = []
        for net in networks:
            first = next((balances[t.key] for t in tokens if t.network == net.key
                          and isinstance(balances.get(t.key), RpcError)), None)
            if first is not None:
                details.append(f"{net.name}: {first}")
        if not quotes:
            errors.append("Harga pasar gagal dimuat")

        rows: list[AssetRow] = []
        for t in tokens:
            raw = balances.get(t.key)
            amount = None if isinstance(raw, (RpcError, type(None))) else Decimal(raw).scaleb(-t.decimals)  # geser koma: raw / 10**decimals
            q = quotes.get(t.price_symbol) if t.price_symbol else None
            if q is None and t.custom and t.address:       # token kustom: harga menurut contract address
                cp = custom_prices.get(t.network)
                q = cp.quotes.get(t.address.lower()) if cp else None
            if q is not None:
                price, change = q.usd, q.change_pct
            elif t.peg_usd is not None:
                price, change = t.peg_usd, None
            else:
                price, change = None, None
            rows.append(AssetRow(t, amount, price, change))

        resolved = {(net, addr): cid for net, cp in custom_prices.items() for addr, cid in cp.resolved.items()}
        eth_q = quotes.get(ETH_PRICE_SYMBOL)
        return Snapshot(
            mode=mode,
            address=address,
            rows=sort_assets(rows),
            usd_idr=usd_idr,
            eth_usd=eth_q.usd if eth_q else None,
            eth_change=eth_q.change_pct if eth_q else None,
            eth_spark=spark,
            errors=errors,
            details=details,
            resolved_ids=resolved,
            price_updates={cid: v for cp in custom_prices.values() for cid, v in cp.fresh.items()},
        )
