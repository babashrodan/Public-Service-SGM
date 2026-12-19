// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20P {
    function balanceOf(address who) external view returns (uint256);
    function allowance(address owner, address spender) external view returns (uint256);
    function decimals() external view returns (uint8);
}

interface IAccess {
    function isAllowed(address who, uint8 minTier) external view returns (bool);
}

/// @title PeerExchange: a non-custodial on-chain order book where members trade
/// directly with one another.
/// @notice Each market pairs a base token (a bond, an FX token, any ERC-20) with a
/// quote token (the settlement stablecoin). Members post limit orders; an incoming
/// order matches the best opposite orders by price, then time. Nothing is held by
/// the exchange: tokens stay in members' wallets until a trade, and each trade moves
/// them wallet to wallet with transferFrom. That way a bond's coupons keep going to
/// whoever actually holds it, and a member who spends their balance elsewhere just
/// has their stale order dropped at match time instead of blocking the book.
///
/// Prices are quote-token units per one whole base token (so a bond quoted at 98.5
/// OSD per bond is 98.5e18). The taker pays a fee in the quote token; makers pay none.
/// Markets can require that both sides are on the AccessRegistry at a minimum tier.
///
/// Not audited. For local testnets and public testnets until it has been reviewed.
contract PeerExchange {
    struct Market {
        address base;
        address quote;
        uint256 baseUnit;     // 10 ** base.decimals()
        uint256 minQty;       // in base units
        uint256 tick;         // price increment
        uint8 minTier;        // 0 = open to anyone
        bool active;
        string symbol;
    }

    struct Order {
        address owner;
        uint32 market;
        bool isBuy;
        uint256 price;
        uint256 qty;          // remaining
        uint64 placedAt;
    }

    uint8 public constant CANCEL_USER = 0;
    uint8 public constant CANCEL_SELF_TRADE = 1;
    uint8 public constant CANCEL_UNFUNDED = 2;
    uint8 public constant CANCEL_ADMIN = 3;
    uint256 public constant MAX_FEE_BPS = 100;

    address public admin;
    address public feeTo;
    IAccess public registry;
    uint256 public takerFeeBps;

    Market[] public markets;
    mapping(uint256 => Order) public orders;
    uint256 public nextOrderId = 1;
    mapping(uint256 => uint256[]) internal bids;  // ascending by price, best last; equal prices: oldest last
    mapping(uint256 => uint256[]) internal asks;  // descending by price, best last; equal prices: oldest last
    mapping(uint256 => uint256) public lastPrice;
    mapping(uint256 => uint256) public volumeQuote;
    uint256 public tradeCount;
    bool private locked;

    event MarketListed(uint256 indexed market, address base, address quote, string symbol, uint8 minTier);
    event MarketActive(uint256 indexed market, bool active);
    event OrderPlaced(uint256 indexed id, uint256 indexed market, address indexed owner, bool isBuy, uint256 price, uint256 qty, bool ioc);
    event OrderRested(uint256 indexed id, uint256 qty);
    event OrderCanceled(uint256 indexed id, uint256 qty, uint8 reason);
    event Trade(uint256 indexed market, uint256 makerOrder, uint256 takerOrder, address indexed maker, address indexed taker,
                bool takerIsBuy, uint256 price, uint256 qty, uint256 quoteAmount, uint256 fee);

    constructor(address _registry, address _feeTo, uint256 _takerFeeBps) {
        require(_takerFeeBps <= MAX_FEE_BPS, "fee");
        admin = msg.sender;
        registry = IAccess(_registry);
        feeTo = _feeTo;
        takerFeeBps = _takerFeeBps;
    }

    modifier onlyAdmin() { require(msg.sender == admin, "admin only"); _; }
    modifier nonReentrant() { require(!locked, "locked"); locked = true; _; locked = false; }

    // ---------------------------------------------------------------- admin

    function listMarket(address base, address quote, uint256 minQty, uint256 tick, uint8 minTier, string calldata symbol)
        external onlyAdmin returns (uint256 id)
    {
        require(base != quote && tick > 0, "market");
        id = markets.length;
        markets.push(Market(base, quote, 10 ** IERC20P(base).decimals(), minQty, tick, minTier, true, symbol));
        emit MarketListed(id, base, quote, symbol, minTier);
    }

    function setMarketActive(uint256 m, bool active) external onlyAdmin {
        markets[m].active = active;
        emit MarketActive(m, active);
    }

    function setFee(uint256 bps, address to) external onlyAdmin {
        require(bps <= MAX_FEE_BPS, "fee");
        takerFeeBps = bps;
        feeTo = to;
    }

    function setAdmin(address to) external onlyAdmin { admin = to; }

    // ---------------------------------------------------------------- trading

    /// @param maxMatches stop after this many fills (0 = 50) so gas stays bounded.
    /// @return id the order id, filled base quantity, quote amount traded (before fee)
    function placeOrder(uint256 m, bool isBuy, uint256 price, uint256 qty, bool ioc, uint256 maxMatches)
        external nonReentrant returns (uint256 id, uint256 filled, uint256 quoteTraded)
    {
        Market storage mk = markets[m];
        require(mk.active, "market closed");
        require(price > 0 && price % mk.tick == 0, "price");
        require(qty >= mk.minQty && qty > 0, "qty");
        require(_member(msg.sender, mk), "not allowed");

        id = nextOrderId++;
        emit OrderPlaced(id, m, msg.sender, isBuy, price, qty, ioc);
        Taker memory t = Taker(m, id, isBuy, price, qty, 0, 0);
        _match(mk, t, maxMatches == 0 ? 50 : maxMatches);
        uint256 remaining = t.remaining;

        if (remaining > 0 && !ioc && remaining >= mk.minQty) {
            if (isBuy) require(IERC20P(mk.quote).balanceOf(msg.sender) >= remaining * price / mk.baseUnit, "quote balance");
            else require(IERC20P(mk.base).balanceOf(msg.sender) >= remaining, "base balance");
            orders[id] = Order(msg.sender, uint32(m), isBuy, price, remaining, uint64(block.timestamp));
            _insert(isBuy ? bids[m] : asks[m], id, price, isBuy);
            emit OrderRested(id, remaining);
        }
        return (id, t.filled, t.quoteTraded);
    }

    struct Taker {
        uint256 m;
        uint256 id;
        bool isBuy;
        uint256 price;
        uint256 remaining;
        uint256 filled;
        uint256 quoteTraded;
    }

    function _match(Market storage mk, Taker memory t, uint256 maxMatches) internal {
        uint256[] storage book = t.isBuy ? asks[t.m] : bids[t.m];
        uint256 matches;
        while (t.remaining > 0 && book.length > 0 && matches < maxMatches) {
            uint256 mid = book[book.length - 1];
            Order storage mo = orders[mid];
            if (t.isBuy ? mo.price > t.price : mo.price < t.price) break;
            uint256 q = t.remaining < mo.qty ? t.remaining : mo.qty;
            if (mo.owner == msg.sender || !_member(mo.owner, mk) || !_funded(mk, mo, q)) {
                // self-trade: cancel the resting order; stale or unfunded maker: drop it
                book.pop();
                emit OrderCanceled(mid, mo.qty, mo.owner == msg.sender ? CANCEL_SELF_TRADE : CANCEL_UNFUNDED);
                mo.qty = 0;
                continue;
            }
            uint256 amt = _settle(mk, t.m, mid, t.id, q, t.isBuy);
            mo.qty -= q;
            t.remaining -= q;
            t.filled += q;
            t.quoteTraded += amt;
            matches++;
            if (mo.qty == 0) book.pop();
        }
    }

    function cancelOrder(uint256 id) external nonReentrant {
        Order storage o = orders[id];
        require(o.qty > 0, "not open");
        require(o.owner == msg.sender || msg.sender == admin, "not yours");
        _remove(o.isBuy ? bids[o.market] : asks[o.market], id);
        emit OrderCanceled(id, o.qty, o.owner == msg.sender ? CANCEL_USER : CANCEL_ADMIN);
        o.qty = 0;
    }

    /// @notice Cancel all of the caller's orders in one market (a market maker's requote).
    function cancelAll(uint256 m) external nonReentrant returns (uint256 n) {
        n = _cancelMine(bids[m], msg.sender) + _cancelMine(asks[m], msg.sender);
    }

    // ---------------------------------------------------------------- views

    function marketCount() external view returns (uint256) { return markets.length; }

    function bookSize(uint256 m) external view returns (uint256 nBids, uint256 nAsks) {
        return (bids[m].length, asks[m].length);
    }

    function bestBid(uint256 m) public view returns (uint256 price, uint256 qty) {
        uint256[] storage b = bids[m];
        if (b.length == 0) return (0, 0);
        Order storage o = orders[b[b.length - 1]];
        return (o.price, o.qty);
    }

    function bestAsk(uint256 m) public view returns (uint256 price, uint256 qty) {
        uint256[] storage a = asks[m];
        if (a.length == 0) return (0, 0);
        Order storage o = orders[a[a.length - 1]];
        return (o.price, o.qty);
    }

    /// @notice Up to n orders on one side, best first.
    function depth(uint256 m, bool buySide, uint256 n)
        external view returns (uint256[] memory ids, uint256[] memory prices, uint256[] memory qtys, address[] memory owners)
    {
        uint256[] storage b = buySide ? bids[m] : asks[m];
        uint256 k = n < b.length ? n : b.length;
        ids = new uint256[](k);
        prices = new uint256[](k);
        qtys = new uint256[](k);
        owners = new address[](k);
        for (uint256 i = 0; i < k; i++) {
            Order storage o = orders[b[b.length - 1 - i]];
            ids[i] = b[b.length - 1 - i];
            prices[i] = o.price;
            qtys[i] = o.qty;
            owners[i] = o.owner;
        }
    }

    // ---------------------------------------------------------------- internals

    function _member(address who, Market storage mk) internal view returns (bool) {
        return mk.minTier == 0 || address(registry) == address(0) || registry.isAllowed(who, mk.minTier);
    }

    function _funded(Market storage mk, Order storage mo, uint256 q) internal view returns (bool) {
        if (mo.isBuy) {
            uint256 amt = q * mo.price / mk.baseUnit;
            return IERC20P(mk.quote).balanceOf(mo.owner) >= amt && IERC20P(mk.quote).allowance(mo.owner, address(this)) >= amt;
        }
        return IERC20P(mk.base).balanceOf(mo.owner) >= q && IERC20P(mk.base).allowance(mo.owner, address(this)) >= q;
    }

    function _settle(Market storage mk, uint256 m, uint256 mid, uint256 id, uint256 q, bool isBuy) internal returns (uint256 amt) {
        Order storage mo = orders[mid];
        amt = q * mo.price / mk.baseUnit;
        uint256 fee = amt * takerFeeBps / 10_000;
        if (isBuy) {
            _pull(mk.quote, msg.sender, mo.owner, amt);
            if (fee > 0) _pull(mk.quote, msg.sender, feeTo, fee);
            _pull(mk.base, mo.owner, msg.sender, q);
        } else {
            _pull(mk.base, msg.sender, mo.owner, q);
            _pull(mk.quote, mo.owner, msg.sender, amt - fee);
            if (fee > 0) _pull(mk.quote, mo.owner, feeTo, fee);
        }
        emit Trade(m, mid, id, mo.owner, msg.sender, isBuy, mo.price, q, amt, fee);
        lastPrice[m] = mo.price;
        volumeQuote[m] += amt;
        tradeCount++;
    }

    /// transferFrom that also accepts tokens which return nothing (USDT-style).
    function _pull(address token, address from, address to, uint256 amount) internal {
        if (amount == 0) return;
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(0x23b872dd, from, to, amount));
        require(ok && (data.length == 0 || abi.decode(data, (bool))), "transfer failed");
    }

    function _insert(uint256[] storage book, uint256 id, uint256 price, bool isBuy) internal {
        uint256 i = book.length;
        // walk past better-or-equal orders from the top so equal prices keep time priority
        while (i > 0) {
            uint256 p = orders[book[i - 1]].price;
            if (isBuy ? p >= price : p <= price) i--;
            else break;
        }
        book.push(id);
        for (uint256 j = book.length - 1; j > i; j--) book[j] = book[j - 1];
        book[i] = id;
    }

    function _remove(uint256[] storage book, uint256 id) internal {
        uint256 n = book.length;
        uint256 i = n;
        for (uint256 j = n; j > 0; j--) {
            if (book[j - 1] == id) { i = j - 1; break; }
        }
        require(i < n, "not in book");
        for (uint256 j = i; j + 1 < n; j++) book[j] = book[j + 1];
        book.pop();
    }

    function _cancelMine(uint256[] storage book, address who) internal returns (uint256 n) {
        uint256 w;
        for (uint256 r = 0; r < book.length; r++) {
            uint256 id = book[r];
            if (orders[id].owner == who) {
                emit OrderCanceled(id, orders[id].qty, CANCEL_USER);
                orders[id].qty = 0;
                n++;
            } else {
                book[w++] = id;
            }
        }
        for (uint256 k = 0; k < n; k++) book.pop();
    }
}
