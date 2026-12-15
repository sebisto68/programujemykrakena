#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fix CORS Issue - Convert absolute URLs to relative paths
Changes https://www.nathub.nl/file.json to /file.json
"""

import os
import sys
from ftplib import FTP
from dotenv import load_dotenv
import re

# Load .env
script_dir = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(script_dir, '.env')
load_dotenv(dotenv_path=env_path, override=True)

def fix_cors_issue():
    """Convert absolute URLs to relative paths to fix CORS"""
    
    print("=" * 60)
    print("FIX CORS ISSUE - Convert to Relative Paths")
    print("=" * 60)
    print()
    
    # Get FTP credentials
    host = os.getenv("FTP_HOST", "")
    port = int(os.getenv("FTP_PORT", "21"))
    user = os.getenv("FTP_USER", "")
    password = os.getenv("FTP_PASSWORD", "")
    remote_dir = os.getenv("DASHBOARD_REMOTE_DIR", "/")
    
    if not host or not user or not password:
        print("❌ ERROR: FTP credentials not found in .env file!")
        return False
    
    try:
        print("🔌 Connecting to FTP server...")
        ftp = FTP()
        ftp.connect(host, port, timeout=30)
        ftp.login(user, password)
        ftp.set_pasv(True)
        print(f"✅ Connected and logged in")
        
        if remote_dir and remote_dir != "/":
            ftp.cwd(remote_dir)
        
        # List files
        print("\n📂 Listing HTML files on server...")
        files = []
        ftp.retrlines('NLST', files.append)
        html_files = [f for f in files if f.endswith('.html') or f.endswith('.htm')]
        
        if not html_files:
            print("⚠️  No HTML files found on server")
            ftp.quit()
            return False
        
        print(f"✅ Found {len(html_files)} HTML file(s): {html_files}")
        
        updated_count = 0
        
        for html_file in html_files:
            print(f"\n📄 Processing: {html_file}")
            
            # Download file
            print(f"   📥 Downloading...")
            content_lines = []
            ftp.retrlines(f'RETR {html_file}', content_lines.append)
            original_content = '\n'.join(content_lines)
            
            # Count absolute URLs
            https_count = len(re.findall(r'https://www\.nathub\.nl/', original_content))
            http_count = len(re.findall(r'http://www\.nathub\.nl/', original_content))
            
            if https_count == 0 and http_count == 0:
                print(f"   ℹ️  No absolute URLs found - skipping")
                continue
            
            print(f"   🔍 Found {https_count} HTTPS and {http_count} HTTP absolute URLs")
            
            # Replace absolute URLs with relative paths
            updated_content = original_content
            
            # Replace https://www.nathub.nl/ with /
            updated_content = re.sub(r'https://www\.nathub\.nl/', '/', updated_content)
            
            # Replace http://www.nathub.nl/ with /
            updated_content = re.sub(r'http://www\.nathub\.nl/', '/', updated_content)
            
            # Also handle without www
            updated_content = re.sub(r'https://nathub\.nl/', '/', updated_content)
            updated_content = re.sub(r'http://nathub\.nl/', '/', updated_content)
            
            # Verify changes
            remaining_https = len(re.findall(r'https://.*nathub\.nl/', updated_content))
            remaining_http = len(re.findall(r'http://.*nathub\.nl/', updated_content))
            
            if remaining_https > 0 or remaining_http > 0:
                print(f"   ⚠️  Still found {remaining_https + remaining_http} absolute URLs")
            else:
                print(f"   ✅ All absolute URLs converted to relative paths")
            
            # Create backup filename
            backup_file = html_file.replace('.html', '_backup_cors.html').replace('.htm', '_backup_cors.htm')
            
            # Upload backup
            print(f"   💾 Creating backup: {backup_file}")
            from io import BytesIO
            ftp.storbinary(f'STOR {backup_file}', BytesIO(original_content.encode('utf-8')))
            
            # Upload updated file
            print(f"   📤 Uploading updated file...")
            ftp.storbinary(f'STOR {html_file}', BytesIO(updated_content.encode('utf-8')))
            print(f"   ✅ {html_file} updated successfully!")
            
            updated_count += 1
        
        ftp.quit()
        print("\n" + "=" * 60)
        print(f"✅ CORS FIX COMPLETE!")
        print("=" * 60)
        print(f"📊 Updated {updated_count} file(s)")
        print(f"🔧 Converted absolute URLs to relative paths")
        print(f"💾 Backups created with '_backup_cors' suffix")
        print()
        print("What changed:")
        print("  BEFORE: https://www.nathub.nl/bot_status_live.json")
        print("  AFTER:  /bot_status_live.json")
        print()
        print("This fixes CORS because:")
        print("  - Relative paths use same protocol as page (http/https)")
        print("  - No cross-origin requests")
        print("  - Browser doesn't block the request")
        print()
        print("Next steps:")
        print("1. Visit: http://www.nathub.nl (use HTTP)")
        print("2. Press Ctrl+Shift+R to hard refresh")
        print("3. Check F12 console - CORS errors should be gone")
        print("4. Make sure dashboard runner is running:")
        print("   python live_dashboard_runner.py")
        
        return True
        
    except Exception as e:
        print()
        print("=" * 60)
        print("❌ FIX FAILED!")
        print("=" * 60)
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    success = fix_cors_issue()
    sys.exit(0 if success else 1)
