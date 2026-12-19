// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20C {
    function transfer(address to, uint256 value) external returns (bool);
    function transferFrom(address from, address to, uint256 value) external returns (bool);
    function decimals() external view returns (uint8);
}

interface IPriceC {
    function price(bytes32 symbol) external view returns (uint256);
}

interface IAccessC {
    function isAllowed(address who, uint8 minTier) external view returns (bool);
}

/// @title CreditMarket: secured loans directly between members, and a secondary
/// market for them.
/// @notice A borrower posts a request (amount, rate, term) and locks collateral in
/// the contract. Any member can fund it; the principal goes straight to the
/// borrower. The borrower repays principal plus simple interest to whoever holds
/// the loan and gets the collateral back. If the loan is overdue past `grace`, or
/// the collateral's oracle value falls so that debt / collateral reaches
/// `liqLtvBps`, the holder takes the collateral. Lenders can sell a loan to another
/// member at a price they set: that is the debt market. Interest runs at the GAIOS
/// rate plus a spread the borrower chooses when posting.
/// Not audited.
contract CreditMarket {
    enum Status { Requested, Active, Repaid, Liquidated, Cancelled, Defaulted }

    struct Loan {
        address borrower;
        address lender;
        address collateral;
        bytes32 collSym;
        uint256 collAmount;
        uint256 principal;
        uint256 rateBps;
        uint256 term;
        uint256 start;
        uint256 salePrice;    // >0 while listed for sale
        Status status;
    }

    uint256 public constant YEAR = 365 days;
    IERC20C public immutable asset;
    IPriceC public immutable oracle;
    IAccessC public immutable registry;
    uint8 public immutable minTier;
    uint256 public immutable maxLtvBps;   // at request
    uint256 public immutable liqLtvBps;   // liquidation trigger
    uint256 public immutable grace;
    Loan[] public loans;
    bool private locked;

    event Requested(uint256 indexed id, address indexed borrower, uint256 principal, uint256 rateBps, uint256 term, bytes32 collSym, uint256 collAmount);
    event Funded(uint256 indexed id, address indexed lender);
    event Repaid(uint256 indexed id, uint256 amount);
    event Liquidated(uint256 indexed id, address indexed by, bool overdue, uint256 ltvBps);
    event Cancelled(uint256 indexed id);
    event Listed(uint256 indexed id, uint256 price);
    event Sold(uint256 indexed id, address indexed from, address indexed to, uint256 price);

    constructor(address _asset, address _oracle, address _registry, uint8 _minTier, uint256 _maxLtvBps, uint256 _liqLtvBps, uint256 _grace) {
        require(_maxLtvBps < _liqLtvBps && _liqLtvBps <= 10_000, "ltv");
        asset = IERC20C(_asset);
        oracle = IPriceC(_oracle);
        registry = IAccessC(_registry);
        minTier = _minTier;
        maxLtvBps = _maxLtvBps;
        liqLtvBps = _liqLtvBps;
        grace = _grace;
    }

    modifier nonReentrant() { require(!locked, "locked"); locked = true; _; locked = false; }
    modifier member() {
        require(minTier == 0 || address(registry) == address(0) || registry.isAllowed(msg.sender, minTier), "not allowed");
        _;
    }

    function loanCount() external view returns (uint256) { return loans.length; }

    function request(address collateral, bytes32 collSym, uint256 collAmount, uint256 principal, uint256 rateBps, uint256 term)
        external member nonReentrant returns (uint256 id)
    {
        require(principal > 0 && term > 0 && rateBps <= 10_000, "terms");
        uint256 v = collateralValue(collateral, collSym, collAmount);
        require(v > 0 && principal * 10_000 <= v * maxLtvBps, "collateral too low");
        require(IERC20C(collateral).transferFrom(msg.sender, address(this), collAmount), "collateral");
        id = loans.length;
        loans.push(Loan(msg.sender, address(0), collateral, collSym, collAmount, principal, rateBps, term, 0, 0, Status.Requested));
        emit Requested(id, msg.sender, principal, rateBps, term, collSym, collAmount);
    }

    function cancel(uint256 id) external nonReentrant {
        Loan storage l = loans[id];
        require(l.status == Status.Requested && msg.sender == l.borrower, "state");
        l.status = Status.Cancelled;
        require(IERC20C(l.collateral).transfer(l.borrower, l.collAmount), "transfer");
        emit Cancelled(id);
    }

    function fund(uint256 id) external member nonReentrant {
        Loan storage l = loans[id];
        require(l.status == Status.Requested, "state");
        require(msg.sender != l.borrower, "own loan");
        l.lender = msg.sender;
        l.start = block.timestamp;
        l.status = Status.Active;
        require(asset.transferFrom(msg.sender, l.borrower, l.principal), "transfer");
        emit Funded(id, msg.sender);
    }

    function amountDue(uint256 id) public view returns (uint256) {
        Loan storage l = loans[id];
        if (l.status != Status.Active) return 0;
        return l.principal + l.principal * l.rateBps * (block.timestamp - l.start) / (10_000 * YEAR);
    }

    function collateralValue(address collateral, bytes32 sym, uint256 amount) public view returns (uint256) {
        return amount * oracle.price(sym) / (10 ** IERC20C(collateral).decimals());
    }

    function ltvBps(uint256 id) public view returns (uint256) {
        Loan storage l = loans[id];
        uint256 v = collateralValue(l.collateral, l.collSym, l.collAmount);
        if (v == 0) return type(uint256).max;
        return amountDue(id) * 10_000 / v;
    }

    function repay(uint256 id) external nonReentrant {
        Loan storage l = loans[id];
        require(l.status == Status.Active, "state");
        uint256 due = amountDue(id);
        l.status = Status.Repaid;
        l.salePrice = 0;
        require(asset.transferFrom(msg.sender, l.lender, due), "transfer");
        require(IERC20C(l.collateral).transfer(l.borrower, l.collAmount), "transfer");
        emit Repaid(id, due);
    }

    function canLiquidate(uint256 id) public view returns (bool) {
        Loan storage l = loans[id];
        if (l.status != Status.Active) return false;
        return block.timestamp > l.start + l.term + grace || ltvBps(id) >= liqLtvBps;
    }

    function liquidate(uint256 id) external nonReentrant {
        Loan storage l = loans[id];
        require(msg.sender == l.lender, "lender only");
        require(canLiquidate(id), "healthy");
        bool overdue = block.timestamp > l.start + l.term + grace;
        uint256 ltv = ltvBps(id);
        l.status = overdue ? Status.Defaulted : Status.Liquidated;
        l.salePrice = 0;
        require(IERC20C(l.collateral).transfer(l.lender, l.collAmount), "transfer");
        emit Liquidated(id, msg.sender, overdue, ltv);
    }

    function list(uint256 id, uint256 price) external {
        Loan storage l = loans[id];
        require(l.status == Status.Active && msg.sender == l.lender, "state");
        l.salePrice = price;
        emit Listed(id, price);
    }

    function buy(uint256 id) external member nonReentrant {
        Loan storage l = loans[id];
        require(l.status == Status.Active && l.salePrice > 0, "not for sale");
        require(msg.sender != l.borrower && msg.sender != l.lender, "party");
        uint256 p = l.salePrice;
        address from = l.lender;
        l.salePrice = 0;
        l.lender = msg.sender;
        require(asset.transferFrom(msg.sender, from, p), "transfer");
        emit Sold(id, from, msg.sender, p);
    }
}
