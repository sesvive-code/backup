package ext.lob.pa.rating

uses gw.financials.PolicyPeriodFXRateCache
uses gw.lob.pa.rating.PACostData
uses gw.pl.persistence.core.Key
uses gw.pl.persistence.core.effdate.EffDatedVersionList
uses gw.api.effdate.EffDatedUtil

class RateGroupCovCostData extends PACostData <RateGroupCovCost_Ext> {
  var _rateGroupId : Key

  construct(effDate : Date, expDate : Date, c : Currency, rateCache : PolicyPeriodFXRateCache, rateGroupIdArg : Key ) {
    super(effDate, expDate, c, rateCache)
    init(rateGroupIdArg)
  }

  private function init(rateGroupIdArg : Key)  {
    assertKeyType(rateGroupIdArg, RateGroups_Ext)
    _rateGroupId = rateGroupIdArg
  }

  construct(c : RateGroupCovCost_Ext) {
    super(c)
    _rateGroupId = c.RateGroup.FixedId
  }

  construct(c : RateGroupCovCost_Ext, rateCache : PolicyPeriodFXRateCache) {
    super(c, rateCache)
    _rateGroupId = c.RateGroup.FixedId
  }

  override function setSpecificFieldsOnCost(line : PersonalAutoLine , cost : RateGroupCovCost_Ext) : void {
    super.setSpecificFieldsOnCost(line, cost)
    cost.setFieldValue("RateGroup", _rateGroupId)
  }

  protected override property get KeyValues() : List<Object> {
    return {_rateGroupId}
  }

  protected override function getVersionedCosts(line : PersonalAutoLine) : List<EffDatedVersionList> {
    var rateVL = EffDatedUtil.createVersionList( line.Branch, _rateGroupId ) as entity.windowed.RateGroups_ExtVersionList
    return rateVL.RateGroupCosts.where(\ rateVL1 -> isCostVersionListForVehicle(rateVL1)).toList()
  }

  private function isCostVersionListForVehicle(rateVL : entity.windowed.RateGroupCovCost_ExtVersionList) : boolean {
    var firstVersion = rateVL.AllVersions.first()
    return firstVersion typeis RateGroupCovCost_Ext
  }


}