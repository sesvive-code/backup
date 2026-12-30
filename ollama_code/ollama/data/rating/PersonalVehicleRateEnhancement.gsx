package ext.lob.pa.rating

uses entity.PersonalAutoLine
uses gw.xsd.w3c.soap11_encoding.Decimal

enhancement PersonalVehicleRateEnhancement : PersonalVehicle {

  property get OwnershipType() : String {
    return this.Ownership_Ext.DisplayName
  }

  property get VehicleAge() : int {
    var vehicleYear = this.Year
    var periodStartYearOfDate = this.Branch.PeriodStart.YearOfDate
    return periodStartYearOfDate - vehicleYear
  }

  property get VehicleType_Ext() : String {
    return this.VehicleType.DisplayName
  }

  property get CustomizedType() : boolean {
    return this.Customized_Ext
  }

  property get DiscountForPrimaryDriver() : boolean {
    var vehicles = this.Branch.PersonalAutoLine.Vehicles
    var primaryVehDriver = this.Drivers.firstWhere(\vehicleDriver -> vehicleDriver.Assignment == Assignment_Ext.TC_PRIMARYDRIVER)
    var otherVehicles = vehicles.where(\vehicle -> vehicle.FixedId != this.FixedId)
    if (otherVehicles.HasElements) {
      return otherVehicles*.Drivers.hasMatch(\vehicleDriver -> vehicleDriver.Assignment == Assignment_Ext.TC_PRIMARYDRIVER and primaryVehDriver.PolicyDriver.FixedId == vehicleDriver.PolicyDriver.FixedId)
    }
    return false
  }

  property get DiscountForSecondaryDriver() : boolean {
    var vehicles = this.Branch.PersonalAutoLine.Vehicles
    var primaryVehDriver = this.Drivers.firstWhere(\vehicleDriver -> vehicleDriver.Assignment == Assignment_Ext.TC_SECONDARYDRIVER)
    var otherVehicles = vehicles.where(\vehicle -> vehicle.FixedId != this.FixedId)
    if (otherVehicles.HasElements) {
      return otherVehicles*.Drivers.hasMatch(\vehicledriver -> vehicledriver.Assignment == Assignment_Ext.TC_SECONDARYDRIVER and primaryVehDriver.PolicyDriver.FixedId == vehicledriver.PolicyDriver.FixedId)
    }
    return false
  }

  property get DiscountForOccationalDriver() : boolean {
    var vehicles = this.Branch.PersonalAutoLine.Vehicles
    var primaryVehDriver = this.Drivers.firstWhere(\vehicleDriver -> vehicleDriver.Assignment == Assignment_Ext.TC_OCCATIONALDRIVER)
    var otherVehicles = vehicles.where(\vehicle -> vehicle.FixedId != this.FixedId)
    if (otherVehicles.HasElements) {
      return otherVehicles*.Drivers.hasMatch(\vehicleDriver -> vehicleDriver.Assignment == Assignment_Ext.TC_OCCATIONALDRIVER and primaryVehDriver.PolicyDriver.FixedId == vehicleDriver.PolicyDriver.FixedId)
    }
    return false
  }
}
