#!/usr/bin/env python3
"""
Script Name: sh3d2espres.py
Description: 
    Converts Sweet Home 3D (.sh3d) models into the YAML configuration format 
    required by ESPresense Companion maps.
    
    Features:
    - Extracts "room" coordinates and specific "node" locations for each floor (level)
    - Normalizes coordinates: shifts origin to bottom-left (0,0), flips Y-axis, 
      and scales centimeters to meters.
    - Optionally, simplifies geometry: Uses Ramer-Douglas-Peucker algorithm to smooth walls.
    - Automatically calculates 3D bounds for each floor.
    - Formats output specifically for ESPresense YAML compatability and readability.

Usage:
    python3 sh3d2espres.py <input_file.sh3d> [-o output.yaml] [-e epsilon]
"""

import zipfile
import xml.etree.ElementTree as ET
import yaml
import sys
import os
import argparse
import math

# === YAML Formatting Helpers ===

# Custom list class for inline formatting (e.g., [x, y]) in YAML output
class InlineList(list):
    pass

def represent_inline_list(dumper, data):
    return dumper.represent_sequence(u'tag:yaml.org,2002:seq', data, flow_style=True)

yaml.add_representer(InlineList, represent_inline_list)


# === Geometry Simplification Algorithms ===

def perpendicular_distance(point, start, end):
    """Calculates perpendicular distance from a point to a line segment."""
    if start == end:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    
    n = abs((end[0] - start[0]) * (start[1] - point[1]) - (start[0] - point[0]) * (end[1] - start[1]))
    d = math.hypot(end[0] - start[0], end[1] - start[1])
    return n / d

def ramer_douglas_peucker(points, epsilon):
    """
    Recursively simplifies a curve of points based on a distance threshold (epsilon).
    Points closer to the line than 'epsilon' are discarded.
    """
    if len(points) < 3:
        return points

    dmax = 0.0
    index = 0
    end = len(points) - 1

    for i in range(1, end):
        d = perpendicular_distance(points[i], points[0], points[end])
        if d > dmax:
            index = i
            dmax = d

    if dmax > epsilon:
        # If max distance > epsilon, recursively simplify both sub-segments
        rec_results1 = ramer_douglas_peucker(points[:index+1], epsilon)
        rec_results2 = ramer_douglas_peucker(points[index:], epsilon)
        # Concatenate results, avoiding duplicate center point
        return rec_results1[:-1] + rec_results2
    else:
        # Otherwise, keep only start and end points
        return [points[0], points[end]]

def simplify_polygon(points, epsilon):
    """
    Wrapper for RDP algorithm to handle closed polygons (rooms).
    """
    if not points:
        return []
    
    # RDP works on open lines, so we close the loop, simplify, then remove the duplicate end
    closed_points = points + [points[0]]
    simplified = ramer_douglas_peucker(closed_points, epsilon)
    
    if simplified and simplified[0] == simplified[-1]:
        simplified.pop()
        
    return simplified


# === Main Conversion Logic ===

def convert_model(input_path, output_path, epsilon):
    if not os.path.exists(input_path):
        print(f"Error: The file '{input_path}' does not exist.")
        sys.exit(1)

    try:
        # 1. Open SH3D file (Zip archive) and parse Home.xml
        with zipfile.ZipFile(input_path, 'r') as sh3d:
            if 'Home.xml' not in sh3d.namelist():
                print(f"Error: '{input_path}' is not a valid Sweet Home 3D file (missing Home.xml).")
                sys.exit(1)
            
            with sh3d.open('Home.xml') as xml_file:
                tree = ET.parse(xml_file)
                root = tree.getroot()

        # 2. Identify Global Bounds for Normalization
        # We scan all points to find the absolute "bottom-left" of the house.
        all_x, all_y = [], []
        
        # Collect points from room definitions
        for point in root.findall(".//point"):
            all_x.append(float(point.get('x')))
            all_y.append(float(point.get('y')))
            
        # Collect points from furniture (to ensure nodes aren't cut off)
        for furn in root.findall(".//pieceOfFurniture"):
            all_x.append(float(furn.get('x')))
            all_y.append(float(furn.get('y')))

        if not all_x:
            print("Error: No coordinates found in the model.")
            sys.exit(1)

        global_min_x = min(all_x)
        global_max_y = max(all_y) # Used for flipping Y-axis (SH3D Y is Down, we want Up)

        # 3. Pre-process Levels to map ID -> Info
        floors_data = []
        levels = root.findall('level')
        # Sort levels by elevation so lowest floor is first
        levels.sort(key=lambda x: float(x.get('elevation', 0)))

        level_map = {}
        all_floor_slugs = []

        for level in levels:
            l_id = level.get('id')
            l_name = level.get('name', 'Unnamed Floor')
            l_slug = l_name.replace(" ", "_")
            l_elev = float(level.get('elevation', 0))
            
            level_map[l_id] = {
                "name": l_name,
                "slug": l_slug,
                "elevation": l_elev,
                "height": float(level.get('height', 250)) # Default height 250cm
            }
            all_floor_slugs.append(l_slug)

        # 4. Process Floors & Rooms
        total_rooms = 0
        total_points = 0

        for level in levels:
            level_id_ref = level.get('id')
            info = level_map[level_id_ref]
            
            # Calculate Z bounds (cm -> meters)
            z_min = round(info['elevation'] / 100, 3)
            z_max = round((info['elevation'] + info['height']) / 100, 3)

            rooms_list = []
            floor_x_values = []
            floor_y_values = []

            # Find all rooms assigned to this level
            rooms = root.findall(f"room[@level='{level_id_ref}']")
            
            for room in rooms:
                room_name = room.get('name') or "Unnamed Room"
                raw_points_list = []
                
                # Normalize raw coordinates
                for pt in room.findall('point'):
                    rx = float(pt.get('x'))
                    ry = float(pt.get('y'))
                    
                    # Transformation:
                    # X: Shift left to 0, scale to meters
                    # Y: Flip axis (max - current), scale to meters
                    nx = (rx - global_min_x) / 100
                    ny = (global_max_y - ry) / 100
                    raw_points_list.append([nx, ny])

                # Apply Geometric Simplification
                simple_points = simplify_polygon(raw_points_list, epsilon)

                # Format points for YAML export
                final_points = []
                for p in simple_points:
                    px = round(p[0], 3)
                    py = round(p[1], 3)
                    final_points.append(InlineList([px, py]))
                    
                    # Track min/max for floor bounds
                    floor_x_values.append(px)
                    floor_y_values.append(py)

                rooms_list.append({
                    "name": room_name,
                    "points": final_points
                })
                
                # Update Statistics
                total_rooms += 1
                total_points += len(final_points)

            # Calculate tight bounding box for the floor
            if floor_x_values:
                f_min_x = min(floor_x_values)
                f_min_y = min(floor_y_values)
                f_max_x = max(floor_x_values)
                f_max_y = max(floor_y_values)
                
                bounds = InlineList([
                    InlineList([f_min_x, f_min_y, z_min]),
                    InlineList([f_max_x, f_max_y, z_max])
                ])
                
                floors_data.append({
                    "id": info['slug'],
                    "name": info['name'],
                    "bounds": bounds,
                    "rooms": rooms_list
                })

        # 5. Process Nodes (Furniture starting with "node:")
        nodes_data = []
        # Search recursively (.//) to find furniture inside groups
        furniture_list = root.findall(".//pieceOfFurniture")
        
        for furn in furniture_list:
            f_name = furn.get('name', '')
            
            if f_name.startswith("node:"):
                clean_name = f_name.replace("node:", "").strip().replace(" ", "_")
                
                raw_x = float(furn.get('x'))
                raw_y = float(furn.get('y'))
                
                nx = round((raw_x - global_min_x) / 100, 3)
                ny = round((global_max_y - raw_y) / 100, 3)
                
                # Determine absolute Z height
                level_id = furn.get('level')
                if level_id in level_map:
                    floor_elev = level_map[level_id]['elevation']
                    current_floor_slug = level_map[level_id]['slug']
                else:
                    floor_elev = 0.0
                    current_floor_slug = "unknown"

                furn_elev = float(furn.get('elevation', 0))
                nz = round((floor_elev + furn_elev) / 100, 3)
                
                # Create ordered floor list: [Current_Floor, Other, Other...]
                node_floors = [current_floor_slug]
                for slug in all_floor_slugs:
                    if slug != current_floor_slug:
                        node_floors.append(slug)

                nodes_data.append({
                    "name": clean_name,
                    "point": InlineList([nx, ny, nz]),
                    "floors": InlineList(node_floors)
                })

        # 6. Export to YAML with Custom Headers
        with open(output_path, 'w', encoding='utf-8') as f:
            
            # Write Floors Section
            f.write("\n# === FLOORS ===\n")
            f.write("floors:\n")
            
            for floor in floors_data:
                f.write(f"\n  # Floor: {floor['name']}\n")
                # Dump individual floor object wrapped in list to get the '-' bullet
                yaml_str = yaml.dump([floor], sort_keys=False, default_flow_style=None)
                f.write(yaml_str)

            # Write Nodes Section
            if nodes_data:
                f.write("\n# === NODES ===\n")
                yaml_str = yaml.dump({"nodes": nodes_data}, sort_keys=False, default_flow_style=None)
                f.write(yaml_str)
        
        # 7. Print Final Summary
        print(f"-" * 60)
        print(f"Conversion Complete: {input_path} -> {output_path}")
        print(f"-" * 60)
        print(f"  Floors Defined : {len(floors_data)}")
        print(f"  Rooms Defined  : {total_rooms}")
        print(f"  Total Points   : {total_points}")
        print(f"  Nodes Defined  : {len(nodes_data)}")
        print(f"  Simplification : {epsilon}m (epsilon)")
        print(f"-" * 60)

    except Exception as e:
        print(f"An unexpected error occurred: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(
        description="Convert Sweet Home 3D (.sh3d) models to ESPresense YAML configuration."
    )
    parser.add_argument(
        "input", 
        help="Path to the .sh3d file"
    )
    parser.add_argument(
        "-o", "--output", 
        default="espresense_map.yaml", 
        help="Output YAML filename (default: espresense_map.yaml)"
    )
    parser.add_argument(
        "-e", "--epsilon", 
        type=float, 
        default=0.15, 
        help="Simplification threshold in meters. (Default: 0.15). Lower for more detail, higher for more simplification."
    )

    if len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        sys.exit(1)

    args = parser.parse_args()
    convert_model(args.input, args.output, args.epsilon)

if __name__ == "__main__":
    main()