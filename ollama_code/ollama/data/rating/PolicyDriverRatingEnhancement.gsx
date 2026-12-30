package ext.lob.pa.rating

enhancement PolicyDriverRatingEnhancement : PolicyDriver {

  property get DriverAge() : int {
    var dateOfBirth = this.DateOfBirth
    if (dateOfBirth == null) {
      throw new IllegalArgumentException("Cannot calculate an age without a date of birth.")
    }
    dateOfBirth = dateOfBirth.trimToMidnight()  // DateOfBirth is currently modeled as datetime, not date-only
    var today = this.Branch.PeriodStart.trimToMidnight()  // DateTime.Today is currently date-only, but let's be paranoid
    if (dateOfBirth > today) {
      throw new IllegalArgumentException("Cannot calculate an age for a date of birth " + dateOfBirth + " that is after today " + today)
    }
    var ret = today.YearOfDate - dateOfBirth.YearOfDate
    var thisYearsBirthDate = Date.createDateInstance(dateOfBirth.MonthOfYear, dateOfBirth.DayOfMonth, today.YearOfDate)
    if (thisYearsBirthDate > today) {
      ret--
    }
    return ret
  }

  property get NumOfYearsLicensed() : int {
    var driver = this.AccountContactRole.AccountContact.getRole(TC_DRIVER) as Driver
    var yearLicensed = driver.YearLicensed
    var perisodStartYearOfDate = this.Branch.PeriodStart.YearOfDate
    return perisodStartYearOfDate - yearLicensed
  }

  property get Gender() : String {
    return "Male"
  }

  property get MaritalStatus_Ext() : String {
    return this.MaritalStatus.DisplayName
  }

  property get NumOfAccidents() : int {
    var driver = this.AccountContactRole.AccountContact.getRole(TC_DRIVER) as Driver
    return this.NumberOfAccidents.Code.toInt() + driver.NumberofAccidents.Code.toInt()
  }

  property get NumOfVioaltions() : int {
    var driver = this.AccountContactRole.AccountContact.getRole(TC_DRIVER) as Driver
    return this.NumberOfViolations.Code.toInt() + driver.NumberofViolations.Code.toInt()
  }

  function driverAssigedVehilces()  {
    var vehicles = this.Branch.PersonalAutoLine.Vehicles
    var assignedvehicles = vehicles.where(\vehicle -> vehicle.Drivers.hasMatch(\vehicleDriver -> vehicleDriver.PolicyDriver.FixedId == this.FixedId))
  }

}
