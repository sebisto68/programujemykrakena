#!/usr/bin/env python3
"""
Test Live Control API - sprawdza czy pozycje są pobierane z Kraken
"""

import requests
import json

API_URL = "http://localhost:5002/api"

def test_health():
    """Test health endpoint"""
    print("🔍 Testing health endpoint...")
    try:
        response = requests.get(f"{API_URL}/health", timeout=5)
        if response.status_code == 200:
            print("✅ API is running!")
            print(json.dumps(response.json(), indent=2))
            return True
        else:
            print(f"❌ Health check failed: {response.status_code}")
            return False
    except Exception as e:
        print(f"❌ Cannot connect to API: {e}")
        print("Make sure live_control_api.py is running on port 5002!")
        return False

def test_positions():
    """Test positions endpoint"""
    print("\n🔍 Testing positions endpoint...")
    try:
        response = requests.get(f"{API_URL}/positions", timeout=10)
        if response.status_code == 200:
            data = response.json()
            print(f"✅ Positions endpoint working!")
            print(f"Found {data.get('count', 0)} open positions:")
            print(json.dumps(data, indent=2))
            return True
        else:
            print(f"❌ Positions request failed: {response.status_code}")
            return False
    except Exception as e:
        print(f"❌ Error fetching positions: {e}")
        return False

def test_status():
    """Test status endpoint (includes positions)"""
    print("\n🔍 Testing status endpoint...")
    try:
        response = requests.get(f"{API_URL}/status", timeout=10)
        if response.status_code == 200:
            data = response.json()
            print(f"✅ Status endpoint working!")
            print(f"Bot status: {data.get('status', 'unknown')}")
            print(f"Open positions count: {data.get('open_positions_count', 0)}")
            
            positions = data.get('open_positions', [])
            if positions:
                print(f"\nOpen positions:")
                for pos in positions:
                    pnl = pos.get('pnl', 0)
                    pnl_pct = pos.get('pnl_pct', 0)
                    pnl_sign = '+' if pnl >= 0 else ''
                    print(f"  - {pos.get('symbol')} {pos.get('side').upper()}: "
                          f"${pnl_sign}{pnl:.2f} ({pnl_sign}{pnl_pct:.2f}%)")
            else:
                print("\nNo open positions")
            return True
        else:
            print(f"❌ Status request failed: {response.status_code}")
            return False
    except Exception as e:
        print(f"❌ Error fetching status: {e}")
        return False

if __name__ == "__main__":
    print("=" * 60)
    print("  LIVE CONTROL API - TEST")
    print("=" * 60)
    
    # Test all endpoints
    health_ok = test_health()
    
    if health_ok:
        positions_ok = test_positions()
        status_ok = test_status()
        
        print("\n" + "=" * 60)
        if health_ok and positions_ok and status_ok:
            print("✅ ALL TESTS PASSED!")
            print("\nDashboard should now show live positions from Kraken.")
        else:
            print("⚠️ SOME TESTS FAILED")
            print("\nCheck if:")
            print("  1. live_control_api.py is running")
            print("  2. LIVE/.env has correct Kraken credentials")
            print("  3. You have open positions on Kraken")
        print("=" * 60)
    else:
        print("\n❌ API is not running!")
        print("\nStart it with: python live_control_api.py")
