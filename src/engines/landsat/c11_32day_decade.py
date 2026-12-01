import ee
import math
from loguru import logger
from dynaconf import settings
from sys import exit

# Configurações do Random Forest (conforme o JS)
rfNTrees = 500
rfBagFraction = 0.5
rfVarPersplit = 9

# Índices Espectrais atualizados conforme o JS
# Nota: No mosaico de 32 dias, as bandas já possuem nomes como 'red', 'nir', etc.
indexes = {
    'CAI': "(b('swir2') / b('swir1'))",
    'NDVI': "(b('nir') - b('red')) / (b('nir') + b('red'))",
    'NDWI': "(b('nir') - b('swir1')) / (b('nir') + b('swir1'))",
    'NDMI': "(b('green') - b('nir')) / (b('green') + b('nir'))",
}

# Bandas para o cálculo de amplitude temporal
landsatBandsWetAmp = [
    'green_wet_amp', 'red_wet_amp', 'nir_wet_amp', 'swir1_wet_amp', 
    'swir2_wet_amp', 'ndvi_wet_amp', 'ndwi_wet_amp', 'ndmi_wet_amp', 'cai_wet_amp'
]

def radians(img):
    return img.toFloat().multiply(math.pi).divide(180)

def getNeibArea(path, row):
    LANDSAT_GRID = ee.FeatureCollection("users/vieiramesquita/LAPIG-PASTURE/VECTORS/LANDSAT_GRID_V3_PASTURE")
    
    neitilesT = []
    neitiles = []
    xW = [1, 1]
    yW = [1, 1]

    for pInc in range(int(path) - xW[0], int(path) + xW[1] + 1):
        for rInc in range(int(row) - yW[0], int(row) + yW[1] + 1):
            pAux, rAux = pInc, rInc

            if int(path) == 1 and pAux == 0: pAux = 233
            elif int(path) == 233 and pAux == 234: pAux = 1

            neitiles.append(f"{pAux}/{rAux}")
            neitilesT.append(f"T{pAux:03d}{rAux:03d}")

    return LANDSAT_GRID.filter(ee.Filter.inList('TILE_T', neitilesT)), neitiles

def spectralFeatures(image):
    """Calcula índices espectrais baseados na lógica do JS"""
    ndvi = image.expression(indexes['NDVI']).select([0], ['ndvi'])
    ndwi = image.expression(indexes['NDWI']).select([0], ['ndwi'])
    ndmi = image.expression(indexes['NDMI']).select([0], ['ndmi'])
    cai = image.expression(indexes['CAI']).select([0], ['cai'])
    
    return image.addBands([ndvi, ndwi, ndmi, cai])

def temporalFeatures(collection):
    """Aplica redutores temporais na coleção de mosaicos"""
    min_img = collection.reduce(ee.Reducer.min())
    max_img = collection.reduce(ee.Reducer.max())
    median_img = collection.reduce(ee.Reducer.median())
    stdv_img = collection.reduce(ee.Reducer.stdDev())
    percs_img = collection.reduce(ee.Reducer.percentile([10, 25, 75, 90]))

    amp_img = max_img.subtract(min_img).rename(landsatBandsWetAmp)

    result = ee.Image().select().addBands([
        min_img, max_img, median_img, amp_img, stdv_img, percs_img
    ])
    return result

def run_classification(grid, decade):
    # Coleção de Mosaicos de 32 dias (Diferença principal do JS)
    mosaic32d = ee.ImageCollection('LANDSAT/COMPOSITES/C02/T1_L2_32DAY')
    LANDSAT_GRID = ee.FeatureCollection("users/vieiramesquita/LAPIG-PASTURE/VECTORS/LANDSAT_GRID_V3_PASTURE")

    landsatWRSPath = grid[1:4]
    landsatWRSRow = grid[4:7]

    classificationArea = LANDSAT_GRID.filter(ee.Filter.eq('TILE_T', grid))
    samplingArea, neighborhoodArea = getNeibArea(landsatWRSPath, landsatWRSRow)

    year_start = ee.Number(decade).subtract(1984)
    year_end = ee.Number(decade).add(11).subtract(1984)
    years_list = ee.List.sequence(1984, 2025).slice(year_start, year_end)

    # SRTM / Terreno
    terrain = ee.Algorithms.Terrain(ee.Image('USGS/SRTMGL1_003'))
    elevation = terrain.select('elevation')
    slope = radians(terrain.select('slope')).multiply(100).rename('slope')

    def process_year(year):
        year = ee.Number(year)
        
        # Datas (Janela de 1 ano conforme o JS)
        startDate = ee.Date.fromYMD(year, 1, 1).advance(-6, 'month') # Aproximação de julho a junho
        endDate = startDate.advance(1, 'year')

        # Processamento da Coleção de Mosaicos
        spectralData = mosaic32d.filterDate(startDate, endDate) \
            .map(spectralFeatures) \
            .select(['green', 'red', 'nir', 'swir1', 'swir2', 'ndvi', 'ndwi', 'ndmi', 'cai'])

        # Redução Temporal
        temporalData = temporalFeatures(spectralData).addBands([elevation, slope])
        
        # Mosaico da vizinhança
        neibCollection = temporalData.clip(samplingArea)

        # Definição das colunas de classe
        year_num = year
        classFieldName = ee.String('cons_').cat(year_num.int().format())
        
        # Ajuste de nomes de colunas conforme os limites de anos
        classFieldName = ee.String(ee.Algorithms.If(
            year_num.gt(2022), 'cons_2022', 
            ee.Algorithms.If(year_num.lt(1985), 'cons_1985', classFieldName)
        ))

        # Amostras de Treinamento
        trainSamples_main = ee.FeatureCollection('users/vieiramesquita/LAPIG-PASTURE/VECTORS/mapa_pastagem_col8_50k_final_v2') \
            .select([classFieldName])

        extra_samples = ee.FeatureCollection('users/vieiramesquita/LAPIG-PASTURE/VECTORS/Pasture_Extra_Brasil_plus_Date_v1_6') \
            .filter(ee.Filter.lte('YearPastur', year))

        def reclass_extra(feat):
            return feat.set(classFieldName, feat.get('is_pasture'))

        reclass_extra_samples = extra_samples.map(reclass_extra).select([classFieldName])

        # Amostras de mosaicos extras
        classFieldName_mosaic = ee.String(ee.Algorithms.If(
            year_num.gt(2024), 'cons_2024', 
            ee.Algorithms.If(year_num.lt(1985), 'cons_1985', classFieldName)
        ))

        extra_mosaic = ee.FeatureCollection('users/vieiramesquita/LAPIG-PASTURE/VECTORS/pasture_extra_mapbiomas_col10_mosaicos_pastagem') \
            .select([classFieldName_mosaic], [classFieldName])

        # Merge de todas as amostras
        trainSamples = trainSamples_main.filterBounds(samplingArea) \
            .merge(reclass_extra_samples.filterBounds(samplingArea)) \
            .merge(extra_mosaic.filterBounds(samplingArea))

        # Classificador
        classifier = ee.Classifier.smileRandomForest(
            numberOfTrees=rfNTrees,
            variablesPerSplit=rfVarPersplit,
            bagFraction=rfBagFraction,
            seed=year
        ).setOutputMode('PROBABILITY')

        # Treinamento
        trainSamplesFeeded = neibCollection.sampleRegions(
            collection=trainSamples.filter(ee.Filter.neq(classFieldName, None)),
            properties=[classFieldName],
            scale=30,
            tileScale=16
        )

        trainedClassifier = classifier.train(trainSamplesFeeded, classFieldName)

        # Classificação
        classification = neibCollection.classify(trainedClassifier).select(0) \
            .rename(ee.String('CY').cat(year_num.int().format()))

        return classification

    classified_years = years_list.map(process_year)

    final_image = ee.Image(ee.ImageCollection(classified_years).toBands()).clip(classificationArea).multiply(10000).toInt()

    return classificationArea.geometry().bounds(), final_image

def submit_task(task_config):
    grid, decade = task_config["grid"], task_config["decade"]
    ROI, image = run_classification(grid, decade)

    decade_next = decade + 10
    if decade_next > 2025:
        decade_next = 2025

    landsatWRSPath = grid[1:4]
    landsatWRSRow = grid[4:7]
    outname = f"br_pasture_lapig_col11_32dayMosaics_v1_{landsatWRSPath}_{landsatWRSRow}_{decade}_{decade_next}"

    task = ee.batch.Export.image.toCloudStorage(
        image=image,
        description=outname,
        bucket="mapbiomas-public-temp",
        fileNamePrefix=f"COLECAO/LANDSAT/PASTURE/C11_32dayMosaics_v1/{outname}",
        region=ROI,
        scale=30,
        maxPixels=1e13,
        crs="EPSG:4326"
    )

    # task = ee.batch.Export.image.toDrive(
    #     image=image, description=outname, 
    #     fileNamePrefix=f"mapbiomas_pasture_c11_32dayMosaics_v1/{outname}",
    #     folder="MAPBIOMAS_TEST_PASTURE",
    #     region=ROI, scale=30, maxPixels=1e13, crs="EPSG:4326"
    # )

    task.start()
    return {"name": outname, "gee_id": task.id, "config": task_config, "retries": 0}
