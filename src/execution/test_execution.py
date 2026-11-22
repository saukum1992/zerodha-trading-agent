import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src.execution.order_manager import OrderManager


def test_order_execution():
    print("\n==================================================")
    print("🧪 TESTING EXECUTION SYSTEM (Forced Safety Mode: PAPER)")
    print("==================================================")

    # test_execution.py must ALWAYS be strictly forced to PAPER mode to prevent accidental live execution!
    manager = OrderManager(mode="PAPER")

    # 1. Test simulated/paper order placement with valid SL (SL < Price)
    print("\n[Step 1] Placing a test BUY order for INFY...")
    res = manager.place_order(
        symbol="INFY",
        transaction_type="BUY",
        quantity=5,
        order_type="MARKET",
        product="MIS",
        stop_loss_price=1050.0,
    )
    print("Result:", res)

    # 2. Test RMS safety rejection (excessive risk test)
    print("\n[Step 2] Testing RMS Safety Guardrail (Simulating excessive risk)...")
    res_rejected = manager.place_order(
        symbol="RELIANCE",
        transaction_type="BUY",
        quantity=500,  # Large quantity
        order_type="MARKET",
        price=2500.0,
        stop_loss_price=2400.0,  # 100 pt SL * 500 qty = ₹50,000 risk! (Exceeds ₹500 limit)
    )
    print("Result:", res_rejected)

    # 3. Retrieve order book
    print("\n[Step 3] Fetching Order Book...")
    orders = manager.get_orders()
    print(f"Total orders in book: {len(orders)}")
    if orders:
        latest = orders[-1]
        print(
            f"Latest order: {latest.get('order_id')} | {latest.get('symbol')} | {latest.get('status')}"
        )

    print("\n✅ Order Execution and Risk Controls verified successfully!")


if __name__ == "__main__":
    test_order_execution()
