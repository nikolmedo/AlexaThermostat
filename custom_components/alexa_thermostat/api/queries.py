"""GraphQL documents sent to https://alexa.<domain>/nexus/v1/graphql."""

from __future__ import annotations

GRAPHQL_PATH = "/nexus/v1/graphql"

ENDPOINTS_QUERY = """
query Endpoints {
  endpoints {
    items {
      id
      friendlyName
      enablement
      displayCategories { primary { value } }
      serialNumber { value { text } }
      model { value { text } }
      manufacturer { value { text } }
      features { name instance operations { name } }
    }
  }
}
"""

THERMOSTAT_STATE_QUERY = """
query getThermostatStates($endpointId: String!) {
  endpoint(id: $endpointId) {
    # LOW latency tolerance reads fresh values; the default (cached) read
    # answers NOT_FOUND for the fan mode. Measured just as fast.
    features(latencyToleranceValue: LOW) {
      name
      instance
      properties {
        name
        ... on RangeValue { rangeValue { value } }
        ... on Setpoint { value { value scale } }
        ... on TemperatureSensor { value { value scale } }
        ... on ThermostatMode { thermostatModeValue }
        ... on Power { powerStateValue }
        ... on Mode { modeValue { value } }
        ... on RelativeHumidity { relativeHumidityValue { value } }
        ... on HvacPrimaryHeaterStage { primaryHeaterStageValue { value } }
        ... on HvacAuxiliaryHeaterStage { auxiliaryHeaterStageValue { value } }
        ... on HvacCoolerStage { coolerStageValue { value } }
        ... on HvacFanStage { fanStageValue { value } }
        ... on ThermostatScheduleScheduleEnabled {
          thermostatScheduleScheduleEnabledValue { value }
        }
        ... on ThermostatScheduleAdaptiveRecoveryEnabled {
          thermostatScheduleAdaptiveRecoveryEnabledValue { value }
        }
        ... on ThermostatScheduleLastActivityType {
          thermostatScheduleLastActivityTypeValue { value }
        }
        ... on ThermostatConfigurationAllowedTemperatureRange {
          thermostatAllowedTemperatureRangeValue {
            heating { minimum { value scale } maximum { value scale } }
            cooling { minimum { value scale } maximum { value scale } }
          }
        }
      }
      configuration {
        ... on RangeConfiguration {
          friendlyName { value { text } }
          supportedRange { minimumValue maximumValue precision }
        }
        ... on ModeConfiguration {
          friendlyName { value { text } }
          modeOptions { value modeResources { friendlyName { value { text } } } }
        }
        ... on HvacConfiguration { numberOfFanStage }
        ... on ThermostatScheduleConfiguration { maxEntryPerDay }
        ... on ThermostatConfiguration { supportedModes }
      }
    }
  }
}
"""

SET_ENDPOINT_FEATURES_MUTATION = """
mutation setEndpointFeatures($featureControlRequests: [FeatureControlRequest!]!) {
  setEndpointFeatures(
    setEndpointFeaturesInput: { featureControlRequests: $featureControlRequests }
  ) {
    featureControlResponses { endpointId featureOperationName }
    errors { endpointId code }
  }
}
"""

# setEndpointFeatures also carries "get" operations; their answer arrives in
# responsePayload. Used for thermostatSchedule/getWeeklySchedule.
GET_WEEKLY_SCHEDULE_MUTATION = """
mutation getWeeklySchedule($featureControlRequests: [FeatureControlRequest!]!) {
  setEndpointFeatures(
    setEndpointFeaturesInput: { featureControlRequests: $featureControlRequests }
  ) {
    featureControlResponses {
      endpointId
      featureOperationName
      responsePayload {
        ... on WeeklyScheduleResponse {
          weeklySchedule {
            temperatureScale
            Monday { ...ScheduleEntryFields }
            Tuesday { ...ScheduleEntryFields }
            Wednesday { ...ScheduleEntryFields }
            Thursday { ...ScheduleEntryFields }
            Friday { ...ScheduleEntryFields }
            Saturday { ...ScheduleEntryFields }
            Sunday { ...ScheduleEntryFields }
          }
        }
      }
    }
    errors { endpointId code }
  }
}

fragment ScheduleEntryFields on ScheduleEntry {
  startTimeInMinutes
  setpoints { lowerSetpoint upperSetpoint }
  fanSetting { mode }
  activityType { activityType }
}
"""
