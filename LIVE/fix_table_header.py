"""
Fix table header - add missing columns
"""
from pathlib import Path

html_path = Path("../htmle do dashboardu/index.html")

print("Reading HTML...")
with open(html_path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

print(f"Total lines: {len(lines)}")

# Find table header
for i, line in enumerate(lines):
    if '<th>🕐 Data</th>' in line and i > 2000:  # After line 2000
        print(f"Found table header at line {i+1}")
        
        # Check current structure
        header_lines = lines[i:i+10]
        print("\nCurrent header:")
        for j, hl in enumerate(header_lines):
            print(f"  {i+j+1}: {hl.rstrip()}")
        
        # Find the line with "Czas"
        czas_idx = None
        for j in range(i, i+10):
            if '<th>⏱️ Czas</th>' in lines[j]:
                czas_idx = j
                break
        
        if czas_idx:
            print(f"\nFound Czas at line {czas_idx+1}")
            
            # Replace with new structure
            indent = '                            '
            new_line = f'{indent}<th>💰 PnL (PLN)</th>\n{indent}<th>📊 Zmiana %</th>\n{indent}<th>⏱️ Czas</th>\n{indent}<th>💼 Cumulative</th>\n'
            
            # Find the PnL (PLN) line
            for j in range(i, i+10):
                if '<th>💰 PnL (PLN)</th>' in lines[j]:
                    # Replace from PnL(PLN) to Czas with new structure
                    lines[j] = new_line
                    # Remove old Czas line
                    if czas_idx != j:
                        lines[czas_idx] = ''
                    break
            
            print("\nNew header structure applied!")
            
            # Show new structure
            print("\nNew header (lines around change):")
            for j in range(max(0, i-1), min(len(lines), i+12)):
                if lines[j].strip():
                    print(f"  {j+1}: {lines[j].rstrip()}")
            
            break

# Save
print("\nSaving changes...")
with open(html_path, 'w', encoding='utf-8') as f:
    f.writelines(lines)

print("Done!")
