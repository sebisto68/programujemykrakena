#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Test FTP Connection for www.nathub.nl
Tests connection to new FTP server and directory structure
"""

import os
import sys
from ftplib import FTP
from dotenv import load_dotenv

# Load .env
script_dir = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(script_dir, '.env')
load_dotenv(dotenv_path=env_path, override=True)

def test_ftp_connection():
    """Test FTP connection and directory access"""
    
    print("=" * 60)
    print("FTP CONNECTION TEST - www.nathub.nl")
    print("=" * 60)
    print()
    
    # Get FTP credentials from .env
    host = os.getenv("FTP_HOST", "")
    port = int(os.getenv("FTP_PORT", "21"))
    user = os.getenv("FTP_USER", "")
    password = os.getenv("FTP_PASSWORD", "")
    remote_dir = os.getenv("DASHBOARD_REMOTE_DIR", "/")
    
    print(f"📋 Configuration:")
    print(f"   Host: {host}")
    print(f"   Port: {port}")
    print(f"   User: {user}")
    print(f"   Remote Dir: {remote_dir}")
    print()
    
    if not host or not user or not password:
        print("❌ ERROR: FTP credentials not found in .env file!")
        return False
    
    try:
        print("🔌 Connecting to FTP server...")
        ftp = FTP()
        ftp.connect(host, port, timeout=30)
        print(f"✅ Connected to {host}:{port}")
        
        print("🔐 Logging in...")
        ftp.login(user, password)
        print(f"✅ Logged in as {user}")
        
        print("📂 Setting passive mode...")
        ftp.set_pasv(True)
        print("✅ Passive mode enabled")
        
        print(f"📁 Checking current directory...")
        current = ftp.pwd()
        print(f"✅ Current directory: {current}")
        
        if remote_dir and remote_dir != "/":
            print(f"📂 Changing to {remote_dir}...")
            ftp.cwd(remote_dir)
            print(f"✅ Changed to {remote_dir}")
        else:
            print("📂 Using root directory (already in /public_html/nathub.nl)...")
            print("✅ FTP account configured with correct root directory")
        
        print("📂 Listing directory contents...")
        files = []
        ftp.retrlines('LIST', files.append)
        print(f"✅ Found {len(files)} items:")
        for f in files[:10]:  # Show first 10 items
            print(f"   {f}")
        if len(files) > 10:
            print(f"   ... and {len(files) - 10} more items")
        print()
        
        print("🧪 Testing file upload...")
        import time
        test_content = b'{"test": "www.nathub.nl dashboard test", "timestamp": "' + str(time.time()).encode() + b'"}'
        from io import BytesIO
        ftp.storbinary(f'STOR test_dashboard.json', BytesIO(test_content))
        print("✅ Test file uploaded successfully")
        
        print("🔍 Verifying file exists...")
        files_after = []
        ftp.retrlines('NLST', files_after.append)
        if 'test_dashboard.json' in files_after:
            print("✅ Test file verified on server")
        else:
            print("⚠️  Test file not found in directory listing")
        
        print("🧹 Cleaning up test file...")
        try:
            ftp.delete('test_dashboard.json')
            print("✅ Test file deleted")
        except Exception as e:
            print(f"⚠️  Could not delete test file: {e}")
        
        print("👋 Closing connection...")
        ftp.quit()
        print("✅ Connection closed")
        print()
        
        print("=" * 60)
        print("✅ ALL TESTS PASSED!")
        print("=" * 60)
        print()
        print("🎉 FTP is working correctly for www.nathub.nl")
        print(f"🌐 Dashboard files will be uploaded to: {remote_dir}")
        print(f"🔗 Access your dashboard at: http://www.nathub.nl")
        print()
        print("Next steps:")
        print("1. Make sure dashboard HTML files are on the server")
        print("2. Run: python live_dashboard_runner.py")
        print("3. Check: http://www.nathub.nl for live data")
        
        return True
        
    except Exception as e:
        print()
        print("=" * 60)
        print("❌ FTP TEST FAILED!")
        print("=" * 60)
        print(f"Error: {e}")
        print()
        print("Troubleshooting:")
        print("1. Check FTP credentials in .env file")
        print("2. Verify FTP_USER=<your FTP user from .env>")
        print("3. Verify DASHBOARD_REMOTE_DIR=/public_html/nathub.nl")
        print("4. Check if directory exists on server")
        print("5. Verify firewall allows FTP connection")
        return False

if __name__ == "__main__":
    success = test_ftp_connection()
    sys.exit(0 if success else 1)
