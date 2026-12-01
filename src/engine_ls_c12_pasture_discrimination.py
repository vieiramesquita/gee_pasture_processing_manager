import ee
import math
from loguru import logger
from dynaconf import settings

def getNeibArea(path, row):
    LANDSAT_GRID = ee.FeatureCollection("users/vieiramesquita/LAPIG-PASTURE/VECTORS/LANDSAT_GRID_V3_PASTURE")
    
    neitilesT = []
    neitiles = []
    xW = [1, 1]
    yW = [1, 1]

    for pInc in range(int(path) - xW[0], int(path) + xW[1] + 1):
        for rInc in range(int(row) - yW[0], int(row) + yW[1] + 1):
            pAux, rAux = pInc, rInc

            if int(path) == 1 and pAux == 0: 
                pAux = 233
            elif int(path) == 233 and pAux == 234: 
                pAux = 1

            neitiles.append(f"{pAux}/{rAux}")
            neitilesT.append(f"T{pAux:03d}{rAux:03d}")

    return LANDSAT_GRID.filter(ee.Filter.inList('TILE_T', neitilesT)), neitiles

def run_classification(grid, year):
    logger.info(f"Running C12 Pasture Discrimination classification for tile {grid} and year {year}")

    landsatWRSPath = grid[1:4]
    landsatWRSRow = grid[4:7]

    samplingArea, neighborhoodArea = getNeibArea(landsatWRSPath, landsatWRSRow)

    main_tile = ee.FeatureCollection('users/vieiramesquita/LAPIG-PASTURE/VECTORS/LANDSAT_GRID_V3_PASTURE') \
        .filter(ee.Filter.eq('TILE_T', grid))

    srtm = ee.Image('NASA/NASADEM_HGT/001')
    pasture_mask = ee.Image(f'projects/ee-vieiramesquita-mapbiomas/assets/C12_ALL_IN/Y{year}')

    precip = ee.Image('projects/ee-vieiramesquita/assets/gpm_preciptation_norm_BR_1998_2025_res') \
        .rename(['rain_normal'])

    elevation = srtm.select('elevation')
    slope = ee.Terrain.slope(elevation).rename(['slope'])

    # Dates matching JS logic (approx one-year window around the target year)
    startDate = f"{year - 1}-07-01"
    endDate = f"{year + 1}-07-01"

    # Winter dates (5 years window)
    winter_startDate = f"{year - 4}-01-01"
    winter_endDate = f"{year}-12-31"

    # NDVI composites
    NDVI_Composite = ee.ImageCollection('LANDSAT/COMPOSITES/C02/T1_L2_32DAY_NDVI') \
        .filterDate(startDate, endDate)

    ndvi_year_median = NDVI_Composite.reduce(ee.Reducer.median())
    ndvi_year_percs = NDVI_Composite.reduce(ee.Reducer.percentile([5, 25, 75, 95]))

    NDVI_Winter_5years = ee.ImageCollection('LANDSAT/COMPOSITES/C02/T1_L2_32DAY_NDVI') \
        .filterDate(winter_startDate, winter_endDate) \
        .filter(ee.Filter.calendarRange(6, 8, 'month'))

    NDVI_W_5years_median = NDVI_Winter_5years.reduce(ee.Reducer.median()).rename('NDVI_w5y_median')
    NDVI_W_5years_max = NDVI_Winter_5years.reduce(ee.Reducer.max()).rename('NDVI_w5y_max')

    # NDWI composites
    NDWI_Composite = ee.ImageCollection("LANDSAT/COMPOSITES/C02/T1_L2_32DAY_NDWI") \
        .filterDate(startDate, endDate)

    ndwi_year_median = NDWI_Composite.reduce(ee.Reducer.median())
    ndwi_year_percs = NDWI_Composite.reduce(ee.Reducer.percentile([5, 25, 75, 95]))

    NDWI_Winter_5years = ee.ImageCollection("LANDSAT/COMPOSITES/C02/T1_L2_32DAY_NDWI") \
        .filterDate(winter_startDate, winter_endDate) \
        .filter(ee.Filter.calendarRange(6, 8, 'month'))

    NDWI_W_5years_median = NDWI_Winter_5years.reduce(ee.Reducer.median()).rename('NDWI_w5y_median')
    NDWI_W_5years_max = NDWI_Winter_5years.reduce(ee.Reducer.max()).rename('NDWI_w5y_max')

    # Feature space
    featureSpace = (ee.Image([
        ndvi_year_median, \
        ndvi_year_percs, \
        NDVI_W_5years_median, \
        NDVI_W_5years_max, \
        ndwi_year_median, \
        ndwi_year_percs, \
        NDWI_W_5years_median, \
        NDWI_W_5years_max, \
        precip, \
        elevation, \
        slope \
    ]) \
        .updateMask(pasture_mask) \
        .clip(samplingArea) \
    )

    classField = f"cons_{year}"

    # Extracting samples
    samples = ee.FeatureCollection('users/vieiramesquita/LAPIG-PASTURE/VECTORS/brasil_mapbiomas_pastagem_col11_consolidado_v2_edited') \
        .select([classField]) \
        .filter(ee.Filter.neq(classField, 0)) \
        .filterBounds(samplingArea)

    def reclass_feat(feat):
        return feat.set(classField, ee.Algorithms.If(ee.Number(feat.get(classField)).eq(1), 0, 1))

    samples = samples.map(reclass_feat)

    samples_plus_features = featureSpace.sampleRegions(
        collection=samples.filter(ee.Filter.neq(classField, None)),
        properties=[classField],
        scale=10,
        tileScale=16
    )

    # smileRandomForest Classifier
    rf_classifier = ee.Classifier.smileRandomForest(
        numberOfTrees=200,
        variablesPerSplit=4,
        bagFraction=0.5,
        seed=2025
    ).setOutputMode('MULTIPROBABILITY')

    rf_classifier = rf_classifier.train(samples_plus_features, classField)

    # Apply classification and flatten to Cultivated/Natural probabilities
    classification = featureSpace.classify(rf_classifier) \
        .arrayFlatten([['Cultivated', 'Natural']]) \
        .clip(main_tile)

    final_image = classification.multiply(100).toByte()

    return main_tile.geometry().bounds(), final_image

def submit_task(task_config):
    grid, year = task_config["grid"], task_config["year"]
    ROI, image = run_classification(grid, year)

    landsatWRSPath = grid[1:4]
    landsatWRSRow = grid[4:7]
    outname = f"LAPIG_BR_PastureD_T{landsatWRSPath}_{landsatWRSRow}_Y{year}"

    # Exporting to Cloud Storage
    task = ee.batch.Export.image.toCloudStorage(
        image=image,
        description=outname,
        bucket="mapbiomas-public-temp",
        fileNamePrefix=f"COLECAO/LANDSAT/PASTURE/LAPIG_BR_PastureDiscrimination_C12_v3/{outname}",
        region=ROI,
        scale=10,
        maxPixels=1e13,
        crs="EPSG:4326"
    )

    # Alternatively to Drive (commented out in configuration files)
    # task = ee.batch.Export.image.toDrive(
    #     image=image,
    #     description=outname,
    #     folder="LAPIG_BR_PastureDiscrimination_C12_v3",
    #     region=ROI,
    #     scale=10,
    #     maxPixels=1e13,
    #     crs="EPSG:4326"
    # )

    task.start()
    logger.info(f"Task submitted successfully: {outname}")
    return {"name": outname, "gee_id": task.id, "config": task_config, "retries": 0}
