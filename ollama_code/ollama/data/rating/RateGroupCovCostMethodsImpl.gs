package ext.lob.pa.rating

uses gw.lob.pa.financials.GenericPACostMethodsImpl


class RateGroupCovCostMethodsImpl extends GenericPACostMethodsImpl<RateGroupCovCost_Ext> {

  construct(owner : RateGroupCovCost_Ext) {
    super(owner)
  }

  override property get Coverage() : Coverage {
    return null
  }

  override property get OwningCoverable() : Coverable {
    return RateGroup.Vehicle
  }

  override property get Vehicle() : PersonalVehicle { return RateGroup.Vehicle }

  property get RateGroup() : RateGroups_Ext {
    return Cost.RateGroup
  }



}
