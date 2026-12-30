package ext.lob.pa.rating

uses entity.PersonalAutoLine
uses gw.lob.pa.financials.GenericPACostMethodsImpl

class SupplementCostMethodsImpl extends GenericPACostMethodsImpl <SupplementCost_Ext> {

  construct(owner : SupplementCost_Ext) {
    super(owner)
  }

  override property get Coverage() : Coverage {
    return null
  }

  override property get OwningCoverable() : Coverable {
    return null
  }

  override property get Vehicle() : PersonalVehicle {

    return null
  }

}