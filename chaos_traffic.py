#!/usr/bin/env python

import carla
import argparse
import logging
import random
import math
import time


# CARLA blueprint ID substrings that reliably identify 2-wheeled vehicles.
# Filtering by name is far more robust than querying number_of_wheels,
# which is often missing or incorrect in the blueprint library.
MOTO_KEYWORDS = [
    'bike', 'motor', 'vespa', 'kawasaki', 'yamaha',
    'harley', 'ducati', 'century', 'omafiets', 'crossbike',
    'yzf', 'ninja'
]

# Keywords to exclude from the small-car pool (heavy/large vehicles)
HEAVY_KEYWORDS = [
    'bus', 'truck', 'van', 'ambulance', 'firetruck',
    'carlacola', 'cybertruck', 't2'
]


def is_motorcycle(bp):
    """Check if a blueprint is a motorcycle/scooter/bike by ID name."""
    bp_id = bp.id.lower()
    return any(kw in bp_id for kw in MOTO_KEYWORDS)


def main():
    argparser = argparse.ArgumentParser(description="CARLA Motorcycle & Small Car Chaos")
    argparser.add_argument('--host', default='127.0.0.1')
    argparser.add_argument('-p', '--port', default=2000, type=int)
    argparser.add_argument('-n', '--number-of-vehicles', default=120, type=int)
    argparser.add_argument('-w', '--number-of-walkers', default=120, type=int)
    argparser.add_argument('--tm-port', default=8000, type=int)
    args = argparser.parse_args()

    logging.basicConfig(level=logging.INFO)
    client = carla.Client(args.host, args.port)
    client.set_timeout(20.0)

    vehicles_list = []
    walkers_list = []
    swerving_vehicles = {}

    try:
        world = client.get_world()
        settings = world.get_settings()
        settings.synchronous_mode = True
        settings.fixed_delta_seconds = 0.05
        world.apply_settings(settings)

        traffic_manager = client.get_trafficmanager(args.tm_port)
        traffic_manager.set_synchronous_mode(True)
        traffic_manager.set_global_distance_to_leading_vehicle(1.0)
        traffic_manager.set_hybrid_physics_mode(True)

        # --- FIXED VEHICLE FILTERING ---
        # Use blueprint ID name matching instead of number_of_wheels attribute,
        # which is unreliable and often missing in CARLA's blueprint library.
        blueprints = world.get_blueprint_library().filter('vehicle.*')
        for bp in sorted(blueprints, key=lambda x: x.id):
            print(bp.id)

        # Pool A: Motorcycles/scooters/bikes — matched by name keywords
        moto_bps = [bp for bp in blueprints if is_motorcycle(bp)]

        # Pool B: Small cars — 4-wheeled, no heavy vehicle keywords, no motos
        small_car_bps = [
            bp for bp in blueprints
            if not is_motorcycle(bp)
            and not any(heavy in bp.id.lower() for heavy in HEAVY_KEYWORDS)
        ]

        # Diagnostic output so you can immediately see what was found
        print(f"[Blueprint pools] Motorcycles: {len(moto_bps)}, Small cars: {len(small_car_bps)}")
        if moto_bps:
            print(f"  Motorcycle IDs: {[bp.id for bp in moto_bps]}")
        else:
            print("  WARNING: No motorcycle blueprints found! Check MOTO_KEYWORDS vs your CARLA version.")

        if not small_car_bps:
            raise RuntimeError("No small car blueprints found. Cannot spawn vehicles.")

        spawn_points = world.get_map().get_spawn_points()
        print(f"Spawning {args.number_of_vehicles} vehicles (targeting 40% motorcycles)...")

        while len(vehicles_list) < args.number_of_vehicles:
            random.shuffle(spawn_points)
            batch = []
            for transform in spawn_points:
                if len(vehicles_list) + len(batch) >= args.number_of_vehicles:
                    break

                # 40% motorcycle (if available), 60% small car
                use_moto = moto_bps and random.random() < 0.4
                bp = random.choice(moto_bps if use_moto else small_car_bps)

                if bp.has_attribute('color'):
                    bp.set_attribute('color', random.choice(
                        bp.get_attribute('color').recommended_values))

                batch.append(
                    carla.command.SpawnActor(bp, transform)
                    .then(carla.command.SetAutopilot(
                        carla.command.FutureActor, True, traffic_manager.get_port()))
                )

            for res in client.apply_batch_sync(batch, True):
                if not res.error:
                    v_id = res.actor_id
                    vehicles_list.append(v_id)
                    v = world.get_actor(v_id)

                    # Swerving effect (great for motorcycles — mimics lane-splitting)
                    if random.random() < 0.35:
                        swerving_vehicles[v_id] = [
                            random.uniform(0.3, 0.6),   # amplitude
                            random.uniform(1.0, 2.0),   # frequency
                            random.random() * 5.0        # phase offset
                        ]

                    traffic_manager.vehicle_percentage_speed_difference(
                        v, random.uniform(-10, 20))
                    traffic_manager.ignore_lights_percentage(v, 2.0)

            world.tick()

        print(f"Spawned {len(vehicles_list)} vehicles total.")

        # --- WALKER SPAWNING ---
        print(f"Spawning {args.number_of_walkers} walkers...")
        world.set_pedestrians_cross_factor(0.6)
        blueprintsWalkers = world.get_blueprint_library().filter('walker.pedestrian.*')
        walker_controller_bp = world.get_blueprint_library().find('controller.ai.walker')

        while len(walkers_list) < args.number_of_walkers:
            walker_batch = []
            for _ in range(min(20, args.number_of_walkers - len(walkers_list))):
                spawn_loc = world.get_random_location_from_navigation()
                if spawn_loc:
                    spawn_loc.z += 0.5
                    bp = random.choice(blueprintsWalkers)
                    walker_batch.append(
                        carla.command.SpawnActor(bp, carla.Transform(spawn_loc)))

            w_results = client.apply_batch_sync(walker_batch, True)
            controller_batch = []
            current_batch_walkers = []
            for res in w_results:
                if not res.error:
                    current_batch_walkers.append(res.actor_id)
                    controller_batch.append(
                        carla.command.SpawnActor(
                            walker_controller_bp, carla.Transform(), res.actor_id))

            c_results = client.apply_batch_sync(controller_batch, True)
            for i, res in enumerate(c_results):
                if not res.error:
                    walkers_list.append({"id": current_batch_walkers[i], "con": res.actor_id})
                    con = world.get_actor(res.actor_id)
                    con.start()
                    con.go_to_location(world.get_random_location_from_navigation())

                    # Walker speed variety
                    w_type = random.random()
                    if w_type < 0.2:
                        con.set_max_speed(5.0)   # Jogger
                    elif w_type < 0.5:
                        con.set_max_speed(0.8)   # Stroller
                    else:
                        con.set_max_speed(1.5)   # Normal

            world.tick()

        print(f"Spawned {len(walkers_list)} walkers total.")
        print("Living city initialized. Press Ctrl+C to stop.")
        start_time = time.time()

        while True:
            elapsed = time.time() - start_time
            for v_id, params in swerving_vehicles.items():
                actor = world.get_actor(v_id)
                if actor and actor.is_alive:
                    amp, freq, phase = params
                    offset = amp * math.sin(freq * elapsed + phase)
                    traffic_manager.vehicle_lane_offset(actor, offset)
            world.tick()

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        settings = world.get_settings()
        settings.synchronous_mode = False
        world.apply_settings(settings)
        print("Cleaning up...")
        client.apply_batch([carla.command.DestroyActor(x) for x in vehicles_list])
        all_ids = []
        for w in walkers_list:
            all_ids.extend([w["id"], w["con"]])
        client.apply_batch([carla.command.DestroyActor(x) for x in all_ids])
        print("Done.")


if __name__ == '__main__':
    main()