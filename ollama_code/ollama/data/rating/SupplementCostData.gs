package ext.lob.pa.rating

uses gw.api.effdate.EffDatedUtil
uses gw.financials.PolicyPeriodFXRateCache
uses gw.lob.pa.rating.PACostData
uses gw.pl.persistence.core.Key
uses gw.pl.persistence.core.effdate.EffDatedVersionList

class SupplementCostData extends PACostData<SupplementCost_Ext> {


  construct(effDate : Date, expDate : Date, c : Currency, rateCache : PolicyPeriodFXRateCache) {
    super(effDate, expDate, c, rateCache)
  }

  construct(c : SupplementCost_Ext) {
    super(c)

  }

  construct(c : SupplementCost_Ext, rateCache : PolicyPeriodFXRateCache) {
    super(c, rateCache)
  }

  override function setSpecificFieldsOnCost(line : PersonalAutoLine, cost : SupplementCost_Ext) : void {
    super.setSpecificFieldsOnCost(line, cost)

  }

  protected override property get KeyValues() : List<Object> {
    return null
  }

  protected override function getVersionedCosts(line : PersonalAutoLine) : List<EffDatedVersionList> {
    return null
  }


}