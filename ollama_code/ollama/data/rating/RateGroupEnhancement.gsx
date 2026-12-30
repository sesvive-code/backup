package ext.lob.pa.rating

enhancement RateGroupEnhancement : RateGroups_Ext {

  property get RateGroup_Ext() : String {

    return this.RateGroupValue.DisplayName
  }

  property get RateGroupCoverageName() : String {
    var coverageName = this.CoverageName
    if(coverageName != "Collision" and coverageName != "Comprehensive") {
      return "OtherCoverages"
    }
    return this.CoverageName
  }

  property get RateGroupVehicleType() : String {

    return  this.Vehicle.VehicleType.DisplayName
  }

}
