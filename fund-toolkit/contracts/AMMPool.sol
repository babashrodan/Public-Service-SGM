// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20 {
    function transfer(address to, uint256 value) external returns (bool);
    function transferFrom(address from, address to, uint256 value) external returns (bool);
    function balanceOf(address who) external view returns (uint256);
}

/// @title AMMPool: a constant-product market (x * y = k) with a 0.3% fee.
/// @notice The on-chain version of the research's SwapExchange, with the same
/// fix as uft/amm.py: price moves against large trades and the pool cannot be
/// drained. Liquidity providers hold shares and earn the swap fees.
contract AMMPool {
    IERC20 public immutable token0;
    IERC20 public immutable token1;
    uint256 public reserve0;
    uint256 public reserve1;
    uint256 public totalShares;
    mapping(address => uint256) public sharesOf;
    uint256 public constant FEE_BPS = 30;
    uint256 private unlocked = 1;

    event Liquidity(address indexed who, int256 amount0, int256 amount1, int256 shares);
    event Swap(address indexed who, address tokenIn, uint256 amountIn, uint256 amountOut);

    modifier lock() { require(unlocked == 1, "locked"); unlocked = 0; _; unlocked = 1; }

    constructor(address _token0, address _token1) {
        token0 = IERC20(_token0);
        token1 = IERC20(_token1);
    }

    function addLiquidity(uint256 amount0, uint256 amount1) external lock returns (uint256 shares) {
        if (totalShares == 0) {
            shares = _sqrt(amount0 * amount1);
        } else {
            uint256 s0 = amount0 * totalShares / reserve0;
            uint256 s1 = amount1 * totalShares / reserve1;
            shares = s0 < s1 ? s0 : s1;
            amount0 = shares * reserve0 / totalShares + 1; // take only the matching ratio
            amount1 = shares * reserve1 / totalShares + 1;
        }
        require(shares > 0, "zero shares");
        require(token0.transferFrom(msg.sender, address(this), amount0), "t0");
        require(token1.transferFrom(msg.sender, address(this), amount1), "t1");
        reserve0 += amount0;
        reserve1 += amount1;
        totalShares += shares;
        sharesOf[msg.sender] += shares;
        emit Liquidity(msg.sender, int256(amount0), int256(amount1), int256(shares));
    }

    function removeLiquidity(uint256 shares) external lock returns (uint256 amount0, uint256 amount1) {
        require(shares > 0 && shares <= sharesOf[msg.sender], "shares");
        amount0 = shares * reserve0 / totalShares;
        amount1 = shares * reserve1 / totalShares;
        sharesOf[msg.sender] -= shares;
        totalShares -= shares;
        reserve0 -= amount0;
        reserve1 -= amount1;
        require(token0.transfer(msg.sender, amount0), "t0");
        require(token1.transfer(msg.sender, amount1), "t1");
        emit Liquidity(msg.sender, -int256(amount0), -int256(amount1), -int256(shares));
    }

    function quote(address tokenIn, uint256 amountIn) public view returns (uint256) {
        (uint256 rIn, uint256 rOut) = tokenIn == address(token0) ? (reserve0, reserve1) : (reserve1, reserve0);
        uint256 inAfterFee = amountIn * (10000 - FEE_BPS);
        return inAfterFee * rOut / (rIn * 10000 + inAfterFee);
    }

    function swapExactIn(address tokenIn, uint256 amountIn, uint256 minOut) external lock returns (uint256 out) {
        require(tokenIn == address(token0) || tokenIn == address(token1), "token");
        out = quote(tokenIn, amountIn);
        require(out >= minOut && out > 0, "slippage");
        bool zeroIn = tokenIn == address(token0);
        require(IERC20(tokenIn).transferFrom(msg.sender, address(this), amountIn), "in");
        require((zeroIn ? token1 : token0).transfer(msg.sender, out), "out");
        if (zeroIn) { reserve0 += amountIn; reserve1 -= out; } else { reserve1 += amountIn; reserve0 -= out; }
        emit Swap(msg.sender, tokenIn, amountIn, out);
    }

    function _sqrt(uint256 y) internal pure returns (uint256 z) {
        if (y > 3) { z = y; uint256 x = y / 2 + 1; while (x < z) { z = x; x = (y / x + x) / 2; } }
        else if (y != 0) { z = 1; }
    }
}
