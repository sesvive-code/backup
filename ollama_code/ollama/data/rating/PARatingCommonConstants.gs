package ext.lob.pa.rating

class PARatingCommonConstants {

  public static final var COVANDRRCODES : HashMap<String, String> = new HashMap<String, String>(){
      "PACollisionCov" -> "Collision_PC_RR",
      "PARentalCov" -> "Rental_Reimbursement_PC_RR",
      "PAUIMPDCov" -> "Underinsured_Motorist_Property_Damage_Limit_PC_RR",
      "PATowingLaborCov" -> "Towing_and_Labor_PC_RR",
      "PAMedPayCov" -> "Medical_Payments_PC_RR",
      "PALiabilityCov" -> "Liability_BI_Property_PC_RR"

  }
  public static final var DISCOUNTS_RATEROUTINE : String = "CommonDiscounts_PC_RR"

  public static final var RATEGROUPS_RR : String = "RateGroups_PC_RR"

  public static final var SUPPLEMENT_PC_RR : String = "Supplement_PC_RR"

}